"""主动开工与被动托管共用的执行编排。"""
from __future__ import annotations

import threading
import time
from uuid import uuid4
from pathlib import Path

from .config import execution_config
from .inference import Cancelled, InferenceRuntime, options, resolve_nl_profile
from .managed import ManagedSession


class Controller:
    def __init__(self, center):
        self.center = center
        self.lock = threading.RLock()
        self.active = False
        self.guard_session = ""
        self.preparing = False
        self.stopping = False
        self.status = "stopped"
        self.message = ""
        self.error = ""
        self.cancel = threading.Event()
        self.thread = None
        self.session: ManagedSession | None = None
        self.inference = InferenceRuntime(center._push, self.phase)
        self.resident = None
        self.resolved = {}
        self._capabilities = None
        self._capabilities_at = 0.0
        self._polling = False
        from .telemetry import Telemetry
        self.telemetry = Telemetry()
        self.pending = None
        self.probe_result = {}
        self.probing = False

    @property
    def working(self):
        return self._busy or bool(getattr(self.center, '_next_spawn', 0))

    @property
    def _busy(self):
        return (self.preparing or self.stopping or self.center.running
                or self.center.history.running or bool(getattr(self.center, 'task_setup', None) and self.center.task_setup.running))

    def phase(self, status, message=""):
        with self.lock:
            self.status, self.message = status, message
        if message:
            self.center._push(f"[center] {message}")

    def snapshot(self):
        cfg = self.center.config()
        return {"active": self.active, "status": self.status, "message": self.message,
                "error": self.error, "preparing": self.preparing, "stopping": self.stopping,
                "hosting_mode": cfg["hosting_mode"],
                "telemetry": self.telemetry.value, "probe": self.probe_result,
                "pending_action": self.pending[0]["action"] if self.pending else "",
                "resolved": {k: v for k, v in self.resolved.items()
                             if k not in ("extra_args", "cmd_template")},
                "managed": self.session.snapshot() if self.session else None}

    def start(self, *, request_start=True, force=False):
        with self.lock:
            if getattr(self.center, 'leases', None) and self.center.leases.running:
                raise ValueError('正在释放租约，请等待服务器确认')
            if self.active:
                return
            if self.preparing or self.stopping:
                raise ValueError("正在取消上一轮准备，请稍后重试")
            if getattr(self.center,"offline",None) and self.center.offline.running:
                raise ValueError("请先停止离线任务")
            execution_config(self.center.config())
            from ...text_encoding.tokenizer import require_training_text
            require_training_text(self.center.config()['mode'])
            if self.center.history.running:
                raise ValueError("请等待历史检查结束")
            if not self.center.identity().get("device_id"):
                raise ValueError("请先连接调度中心")
            session = ManagedSession(self.center)
            if request_start:
                session.request_start(force=force)
            self.active = True
            self.guard_session = uuid4().hex
            self.error = ""
            self.session = session
            self.pending = None
            self.cancel = threading.Event()
            self._capabilities = None
            self.phase("managed_idle", "设备已托管，等待中心指令")
            self._native_session()

    def _native_session(self):
        from ...center_runtime.nl_execution import supported
        from .resident import ResidentSession
        cfg = self.center.config()
        if self.resident is None and cfg.get("nl_engine") == "native" and supported(cfg):
            self.resident = ResidentSession(self.center)
            self.resident.anticipate(cfg)

    def resume(self, *, force=False):
        with self.lock:
            if not self.active or not self.session or self.session.closed:
                raise ValueError('请先开始托管')
            if self.stopping:
                raise ValueError('正在停止并保存当前分片，请稍后再继续')
            if self.center.running or self.center.history.running or self.pending or self.preparing:
                raise ValueError('当前分片或调整仍在收尾，请完成后再继续')
            # 显式恢复取代失败后的待重启计时，由中心确认后再启动。
            with self.center._lock:
                self.center._next_spawn = 0.0
                self.center._restarts = 0
                self.center._wanted = False
            self.session.request_start(force=force)
            self.error = ''
            self.center.save_config(wanted=True)
            self.phase('managed_idle', ('正在强制继续' if force else '正在恢复自动接单') + '，等待中心确认')

    def recover(self):
        with self.lock:
            with self.center._lock:
                if (not self.active or not self.center._wanted or not self.center._next_spawn
                        or time.time() < self.center._next_spawn or self.center.running
                        or self.preparing or self.stopping or self.pending or self.center.history.running):
                    return
                if self.session and (self.session.automation.get('desired') == 'paused'
                                     or self.session.automation.get('dispatch', {}).get('running') is False):
                    self.center._wanted = False
                    self.center._next_spawn = 0.0
                    return
            self.launch()

    def launch(self, command=None):
        with self.lock:
            if getattr(self.center, 'leases', None) and self.center.leases.running:
                raise ValueError('正在释放租约，请等待服务器确认')
            if self.preparing or self.stopping or self.center.running:
                raise ValueError("设备已在准备或执行")
            self.preparing = True
            self.error = ""
            self.cancel = threading.Event()
            self.center._wanted = True
            self.center._next_spawn = 0.0
            cfg = self.center.config()
            cancel = self.cancel
            self.thread = threading.Thread(target=self._prepare, args=(cfg, cancel, command, self.session),
                                           name="center-prepare", daemon=True)
            if self.session:
                self._native_session()
            self.thread.start()

    def _prepare(self, cfg, cancel, command, session):
        try:
            self.phase("preparing", "准备本机打标配置")
            from ...center_runtime.nl_execution import supported as lease_execution
            if session and lease_execution(cfg):
                from ...config import ConfigError
                from ...hardware import visible_gpus

                self.inference.stop(True)
                self.inference.local_required = False
                resolved = {**cfg, "lease_execution": True}
                if not cfg["nl_model"]:
                    try:
                        profile, _, _ = resolve_nl_profile(cfg, visible_gpus())
                    except ConfigError:
                        # 旧默认档不可用时，仍可领取指定其他模型的租约。
                        pass
                    else:
                        resolved["nl_model"] = profile.model.key
            else:
                resolved = self.inference.prepare(cfg, self.center.credentials.effective_token(), cancel)
            with self.center._lock:
                if cancel.is_set() or not self.active:
                    raise Cancelled("已停止")
                self.resolved = resolved
                self.center._spawn(resolved)
            self.phase("running", "开始领片，按租约准备模型" if resolved.get("lease_execution") else "模型已就绪，开始领片")
            self._capabilities = None
            if command and session:
                session.record(command, "applied")
        except Cancelled:
            self.inference.stop(cfg["stop_service"])
            if command and session:
                session.record(command, "canceled", "本机已停止")
        except Exception as exc:
            self.error = self.center.credentials.redact(str(exc))
            self.phase("failed", self.error)
            self.center._wanted = False
            self.inference.stop()
            if not session:
                self.active = False
                self.center.save_config(wanted=False)
            if command and session:
                session.record(command, "failed", self.error)
        finally:
            self.preparing = False
            if not self.active and self.status != "failed":
                self.phase("stopped")
            elif cancel.is_set() and not self.stopping:
                self.phase("managed_idle" if session else "stopped")

    def stop_work(self):
        with self.lock:
            self.stopping = True
            self.cancel.set()
            if self.pending:
                self.pending[1].record(self.pending[0], "canceled", "已停止，待执行调整已取消")
                self.pending = None
            (self.center.dir / "drain-request").unlink(missing_ok=True)
            self.center.history.cancel.set()
            resident, self.resident = self.resident, None
        try:
            if resident:
                resident.close()
            self.center._stop_worker()
            self.inference.stop(self.center.config()["stop_service"])
            history_thread = self.center.history.thread
            if history_thread and history_thread is not threading.current_thread() and history_thread.is_alive():
                history_thread.join(timeout=10)
            thread = self.thread
            if thread and thread is not threading.current_thread() and thread.is_alive():
                thread.join(timeout=10)
            if thread and thread.is_alive():
                self.phase("stopping", "正在等待模型准备取消")
            else:
                self.phase("managed_idle" if self.active and self.session else "stopped")
        finally:
            self.stopping = False

    def stop(self):
        with self.lock:
            self.active = False
            self.stopping = True
            self.cancel.set()
            session = self.session
            if session:
                session.closed = True
                with session.lock:
                    session._persist()
        self.center.history.cancel_background()
        self.stop_work()
        if session:
            session.status = "released"
            threading.Thread(target=self._release, args=(session,),
                             name="center-release", daemon=True).start()
        self.center.save_config(wanted=False)

    def _release(self, session):
        try:
            session.poll({"status": "released", "running": False}, {}, released=True)
        except Exception as exc:
            self.center._push(f"[center] 退出托管通知未送达：{exc}")

    def tick(self):
        if not self.active or self.stopping:
            return
        if self.session and not self.session.closed:
            self.session.connection_notice()
        self.telemetry.refresh()
        if self.pending and not self._busy:
            with self.lock:
                if not self.active or not self.pending or self._busy:
                    return
                command, session = self.pending
                self.pending = None
                (self.center.dir / "drain-request").unlink(missing_ok=True)
                if command["action"] == "configure":
                    try:
                        if any(not self.center.config().get('allow_remote_'+key,False) for key in command['config']):
                            raise ValueError('本机已关闭对应远程并发授权，调整未应用')
                        if self.resident:
                            self.resident.release()
                        self.inference.stop(True)
                        self.center.save_config(**command["config"])
                        self.resolved = {}
                        session.record(command, "applied")
                        self.phase("managed_idle", "并发配置已更新，等待自动接单")
                    except Exception as exc:
                        session.record(command, 'failed', str(exc))
                        self.phase('managed_idle', '并发调整失败，请查看指令结果')
                else:
                    self._launch_probe(command, session)
        if self.center.running and not self.inference.healthy():
            self.center._push("[center] 模型服务已退出，停止当前任务并准备恢复")
            self.center._stop_worker(graceful=False)
            if not self.active or self.stopping:
                return
            self.center._wanted = True
            self.center._schedule_restart(1)
            self.phase("recovering", "等待恢复模型服务")
        if not self.working:
            if self.status in ("running", "recovering"):
                self.inference.stop(self.center.config()["stop_service"])
                failed = self.center._last_rc not in (None, 0)
                if self.session:
                    self.phase("failed" if failed else "managed_idle",
                               "本轮执行失败，等待中心指令" if failed else "本轮已结束，等待中心指令")
                else:
                    self.active = False
                    self.center.save_config(wanted=False)
                    self.phase("failed" if failed else "stopped",
                               "本轮执行失败，请查看日志" if failed else "本轮已结束")
        if self.session and time.time() >= self.session.next_poll and not self._polling:
            self.session.next_poll = time.time() + (30 if self.session.status == "unsupported" else 5)
            self._polling = True
            threading.Thread(target=self._poll, args=(self.session,),
                             name="center-managed", daemon=True).start()

    def _poll(self, session):
        try:
            if self._capabilities is None or time.monotonic() - self._capabilities_at >= 30:
                catalog = options()
                self._capabilities = {"devices": catalog["devices"], "engines": catalog["engines"],
                                      "actions": ["configure", "probe", "force_continue", "artist_review"],
                                      "engine_status": catalog["engine_status"],
                                      "tag_models": [{"backend": x["backend"], "ready": x["ready"]}
                                                     for x in catalog["tag_models"]],
                                      "nl_models": [{k: x.get(k) for k in
                                                     ("key", "raw_ready", "ready", "gguf_ready", "quantized")}
                                                    for x in catalog["nl_models"]]}
                self._capabilities_at = time.monotonic()
            from ...center_runtime.nl_language import supported_config
            from ...center_runtime.nl_execution import model_preferences, supported as lease_execution
            config = self.center.config()
            self._capabilities["nl_language_plan_v1"] = supported_config(config, self.resolved)
            engine = config.get("nl_engine")
            language_models = (
                lease_execution(config) and engine in ("llamacpp", "native")
                and engine in self._capabilities["engines"])
            self._capabilities["nl_language_plan_v2"] = language_models
            self._capabilities["nl_language_plan_v3"] = language_models
            self._capabilities["nl_language_models"] = model_preferences(config)
            self._capabilities["follow_task_models"] = bool(config.get("follow_task_models") and lease_execution(config))
            setup = config.get("task_setup") or {}
            task_weights = []
            if isinstance(setup, dict) and setup.get("identity") == self.center.identity_key():
                for row in setup.get("rows", []):
                    if (not isinstance(row, dict) or row.get("role") not in ("nl", "zh", "en")
                            or not isinstance(row.get("model"), str) or not row["model"]
                            or not isinstance(row.get("precision"), str)
                            or not isinstance(setup.get("repo"), str) or not setup["repo"]
                            or not isinstance(setup.get("package", ""), str)):
                        continue
                    files_ready = all(isinstance(row.get(field), str) and Path(row[field]).is_file()
                                      for field in ("gguf", "mmproj"))
                    if (files_ready and config.get("nl_engine") == "native"
                            and row.get("model") != "torii-gate-0.5"):
                        metadata = row.get("metadata")
                        files_ready = isinstance(metadata, str) and Path(metadata).is_dir()
                    task_weights.append({"repo": setup.get("repo", ""),
                                         "package": setup.get("package", ""),
                                         "role": row["role"], "model": row.get("model", ""),
                                         "precision": row.get("precision", ""), "ready": files_ready})
            self._capabilities["nl_task_weights"] = task_weights
            state = {"status": self.status, "message": self.message, "error": self.error,
                     "running": self.center.running, "last_rc": self.center._last_rc,
                     "preparing": self.preparing,
                     "progress": self.center.progress(),
                     "telemetry": self.telemetry.value,
                     "resolved": {k: self.resolved[k] for k in ("concurrency", "tag_batch", "tag_device", "nl_device", "nl_engine", "nl_model") if k in self.resolved},
                     "probe": self.probe_result,
                     "pending_action": self.pending[0]["action"] if self.pending else "",
                     "history_running": self.center.history.running,
                     "history_status": self.center.history.status,
                     "history_message": self.center.history.message}
            from ...center_runtime.delivery_state import snapshot as delivery_snapshot
            from .artist_review import pending as pending_review, automatic, try_automatic
            cfg = self.center.config()
            delivery = delivery_snapshot(cfg['out_dir'])
            has_review = pending_review(delivery)
            auto_review = automatic(cfg, delivery)
            if has_review:
                review = delivery['report']['artist_reinject']
                state['artist_review'] = {'lease_id': delivery['lease_id'], 'status': delivery['status'],
                                          'review_count': review['review_count'], 'image_count': review.get('image_count'),
                                          'image_ids': (review.get('image_ids') or [])[:20]}
            if not self.center.running and getattr(self.center, '_next_spawn', 0):
                state.update(status='recovering', message='执行暂时中断，等待自动补传或恢复')
            elif session.start_requested and not self.working and self.status == 'failed':
                state.update(status='managed_idle', error='', message='等待中心确认恢复接单')
            if auto_review and not self.working:
                state.update(status='recovering', message='等待按画师表自动修正并补报')
            commands = session.poll(state, self._capabilities)
            if session.automation.get('desired') == 'paused':
                with self.lock, self.center._lock:
                    self.center._next_spawn = 0.0
                    self.center._wanted = False
            if (session.automation.get('dispatch', {}).get('running') is False
                    and not self.center.running and not self.preparing):
                with self.center._lock:
                    self.center._next_spawn = 0.0
                    self.center._wanted = False
            for command in commands:
                with self.lock:
                    if not self.active or self.session is not session:
                        return
                    try:
                        validated = session.validate(command)
                        if validated is None:
                            continue
                        action, changes = validated
                        if command.get('canceled') is True:
                            session.last_seq = command['seq']
                            session.record(command, 'canceled', '中心已取消旧指令')
                            continue
                        if action == "start" and (self.center.running or self.preparing) and not self.probing:
                            # 轮询响应可能使用启动前快照；重复开始按幂等确认处理。
                            session.last_seq = command["seq"]
                            session.record(command, "applied")
                            continue
                        if action == 'start' and (self.stopping or self.center.history.running or self.pending):
                            # 开始指令依据请求发出时的快照生成；本机可能刚进入检查。
                            # 保留未确认指令，下一轮空闲后执行，避免误报失败并永久暂停。
                            break
                        if action == 'start' and auto_review and try_automatic(self.center, session, delivery):
                            # 中心可能已排好 start。先让同一租约补报，再确认这条开始指令。
                            break
                        if action == 'start' and has_review and delivery['report'].get('auto_force_failed'):
                            session.last_seq = command['seq']
                            session.record(command, 'failed', '自动修正未完成，请先处理画师核对记录')
                            continue
                        if action == "check":
                            session.last_seq = command["seq"]
                            session.record(command, "accepted")
                            self.center.history.launch(command, session)
                            continue
                        if action == 'artist_review':
                            session.last_seq = command['seq']
                            session.record(command, 'accepted')
                            from .artist_review import start as resolve_artist
                            resolve_artist(self.center, changes['policy'], changes['lease_id'], command, session)
                            continue
                        session.last_seq = command["seq"]
                        session.record(command, "accepted")
                        if action in ("configure", "probe"):
                            if self.pending or self.probing:
                                raise ValueError("已有调整或探测正在执行")
                            if not self.center.running and not self.preparing:
                                with self.center._lock:
                                    self.center._next_spawn = 0.0
                                    self.center._wanted = False
                            self.pending = (command, session)
                            if self.working:
                                (self.center.dir / "drain-request").touch()
                                self.message = "完成当前分片后" + ("调整并发" if action == "configure" else "探测并发")
                            continue
                        if action == "start":
                            self.launch(command)
                        elif action == "stop":
                            self.stopping = True
                            self.cancel.set()
                        elif action != "stop":
                            session.record(command, "applied")
                    except Exception as exc:
                        if (isinstance(command, dict) and isinstance(command.get("id"), str)
                                and command.get("session_id") == session.id
                                and type(command.get("seq")) is int
                                and command["seq"] in (session.last_seq, session.last_seq + 1)):
                            session.last_seq = command["seq"]
                            session.record(command, "failed", str(exc))
                            continue
                        else:
                            raise
                if action == "stop":
                    self.stop_work()
                    session.record(command, "applied")
            if auto_review and not commands:
                try_automatic(self.center, session, delivery)
            from .artist_backlog import schedule as schedule_artist_backlog
            schedule_artist_backlog(self.center, session)
        except Exception as exc:
            if session and not session.closed:
                session.failed(exc)
        finally:
            self._polling = False

    def _launch_probe(self, command, session):
        from .probe import run
        self.preparing = True
        self.probing = True
        self.probe_result = {}
        self.cancel = threading.Event()
        self.phase("probing", "使用本机已有图片探测并发")
        def execute():
            try:
                if self.resident:
                    self.resident.release()
                self.probe_result = run(self.center, self.inference, self.cancel, self.phase)
                if session:
                    session.record(command, "applied")
                self.phase("managed_idle" if session else "stopped", "并发探测完成；建议值可在模型配置中采用")
            except Cancelled:
                if session:
                    session.record(command, "canceled", "探测已停止")
                self.phase("managed_idle" if session else "stopped")
            except Exception as exc:
                self.probe_result = {"error": self.center.credentials.redact(str(exc))}
                if session:
                    session.record(command, "failed", str(exc))
                self.phase("managed_idle" if session else "stopped", "探测失败，请查看报告")
            finally:
                self.inference.stop(True)
                self.resolved = {}
                self.preparing = False
                self.probing = False
                self._capabilities = None
        self.thread = threading.Thread(target=execute, name="center-probe", daemon=True)
        self.thread.start()

    def probe(self):
        with self.lock:
            if getattr(self.center, 'leases', None) and self.center.leases.running:
                raise ValueError('正在释放租约，请等待服务器确认')
            if self.active or self.working or self.center.offline.running:
                raise ValueError("请先停止本机任务；托管设备由服务端下发探测")
            self._launch_probe(None, None)
        return self.center.snapshot()
