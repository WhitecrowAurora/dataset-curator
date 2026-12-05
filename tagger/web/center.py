"""调度中心 Web 门面：保存本机配置、身份和日志，管理 worker 子进程。

模型准备与主动/被动执行由 center_runtime 编排；任务、申报与租约归还仍走
fox_worker。页面看板只读状态，打开页面不会领片。
"""

from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
from .center_runtime.config import EXECUTION_DEFAULTS, execution_config
from ..center_runtime.network import DEFAULTS as NETWORK_DEFAULTS, config as network_config, environment as network_environment
from ..center_runtime import download_network
from .center_runtime.secrets import Credentials
from .center_runtime.controller import Controller
from ..guard import GuardPolicy, normalize_guard_policy, resolve_guard_policy
from ..storage.atomic import write_bytes
from ..runtime.processes import spawn_owned
from ..center_runtime.identity import saved_path
from ..center_runtime.model_lifecycle import EXIT_RELOAD

ROOT = Path(__file__).resolve().parents[2]
CENTER_DIR = ROOT / "work" / "center"

DEFAULTS = {
    "server": "",
    "user_id": "",
    # 打标服务地址（本机 serve 或外部 API 的中转都行）。
    "tag_url": "http://127.0.0.1:8000",
    "mode": "both",                 # both / tag / nl（能产哪几侧，硬约束）
    # 派工倾向：只影响服务端把哪种片排在前面，不改变本机产出什么。
    # "" = 不挑（老口径）；tag/nl = 只接缺那侧的片；pref-tag/pref-nl = 优先那侧。
    "parts_pref": "",
    "out_dir": str(ROOT / "work" / "fox-work"),
    "interval": 120,                # 心跳秒；0 = 用服务端建议值
    "extra_args": "",               # 追加给 tagger client 的参数（高级）
    "cmd_template": "",             # 非空则完全覆盖自动拼的命令（高级）
    # 保留旧配置字段；在线等待统一由托管会话执行，worker 不自行轮询空池。
    "wait": False,
    "idle_timeout": 0,
    "max_packages": 0,              # 中心按接单轮次累计，重连保留（0 = 不限）
    # 分片下载：并发连接数 + 开工前测速选最快 CDN 边缘。
    # 国内到 HF 单条 TCP 常被限速，多连接才是把带宽吃满的那一半；
    # 选优那一半是靠 2MiB 的探测把 v4/v6 里最快的那条路钉住。
    "download_conns": 4,            # 1 = 单流；4~8 条足够
    "cdn_probe": True,              # 关掉只省几秒探测，多连接照旧
    # 看门狗：子进程非主动退出（崩溃、被杀内存、网络断到进程自己抛死）时自动
    # 按退避重新拉起。关掉就回到"崩了就停在已停止，等人再点开始"的老行为。
    "watchdog": True,
    **EXECUTION_DEFAULTS,
    **NETWORK_DEFAULTS,
    **download_network.DEFAULTS,
    "wanted": False,
    "task_setup": {},
    "auto_upload": True,
    "auto_start_on_connect": True,
    "guard": True,
    "guard_policy": {},
    "ignore_artist_conflicts": False,
    "artist_conflict_policy": "force",
    "ignore_artist_conflicts_and_continue": True,
}

# 看门狗策略。FATAL_RC 是"重启也救不了"的退出码：2 配置/用法、3 认证、
# 5 租约失效、6 本地产物完整性未通过、7 连续失败到上限。其余一律当偶发处理。
FATAL_RC = {2, 3, 5, 6, 7}
RESTART_BASE = 3.0        # 首次退避 3s，之后翻倍：3/6/12/24/48/60
RESTART_MAX = 60.0
HEALTHY_SECONDS = 600.0   # 跑满 10 分钟就算这次是健康的，退避归零
WATCHDOG_TICK = 1.0       # 看门狗巡一圈的间隔（测试会把它调小）

LOG_LINES = 400

# 这几个键清空没有意义（清掉只会让下一次启动必然失败），空串一律当"没填"。
_NON_EMPTY = {"server", "user_id", "tag_url", "out_dir", "mode"}

MODES = ("both", "tag", "nl")

# 派工倾向（服务端 dispatch.PARTS_CHOICES 去掉 both 之后的写法）：
#   ""        不挑，接任何还欠东西的片（老口径，两侧都做）
#   "tag" / "nl"            **只接**缺这一侧的片，没有就空转等
#   "pref-tag" / "pref-nl"  优先缺这一侧的片，另一侧也能做（兜底接）
# 空串是有效值（= 不传 --parts），所以不能加进 _NON_EMPTY。
PARTS_PREFS = ("", "tag", "nl", "pref-tag", "pref-nl")


def _num(val, default: float = 0.0) -> float:
    """配置里的数字可能被手改成垃圾值，转不动就当 0，别让点「开始」变成 500。"""
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


class CenterError(RuntimeError):
    """消息直接给页面显示。"""


def _kill_tree(pid: int, *, force: bool = False) -> None:
    """终止 pid 及其全部子孙进程。

    Windows 用 `taskkill /T` 按父子链收（没有进程组语义）；POSIX 靠
    `start_new_session` 建出来的进程组整组终止；故障恢复用 SIGKILL 保留租约。
    两边的失败都咽掉：进程可能已经自己退了，那不是错误。
    """
    if not pid:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL if force else signal.SIGTERM)
    except (OSError, AttributeError):
        pass


class Center:
    def __init__(self, work_dir: Path | None = None):
        self.dir = Path(work_dir or CENTER_DIR)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.dir / "center.json"
        # worker 自己的身份文件（它写，我们只读）。用环境变量指过来，
        # 否则它会写到 ~/.config/fox-label/worker.json，卸载留垃圾。
        self.worker_cfg = self.dir / "worker.json"
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._log: collections.deque[str] = collections.deque(maxlen=LOG_LINES)
        self._started_at = 0.0
        self._last_rc: int | None = None
        # 看板缓存。snapshot() 是每个接口的返回值，而取看板要打一次 HTTP
        # （连不上时最长 6s）——不缓存的话点「开始」「停止」都得先陪等一轮超时。
        from .center_runtime.board import BoardCache
        self._board_cache = BoardCache()
        from .center_runtime.connection import ConnectionHealth
        self._connection = ConnectionHealth()
        self._connection_identity = None
        # 看门狗状态：_wanted 是"用户希望它在跑"，和 running（此刻真在跑）分开。
        # 用户点停止 → _wanted=False，进程被我们杀掉也不会被拉起；进程自己崩了 →
        # _wanted 仍为 True，到点自动重新拉起。
        self._wanted = False
        self._next_spawn = 0.0
        self._restarts = 0
        self._spawn_at = 0.0
        self._argv: list[str] = []
        self._totals = {"successful": 0, "skipped": 0, "failed": 0}
        self.credentials = Credentials(self.dir)
        from ..storage.logs import RunLog
        self.log_file = RunLog(self.dir / 'logs', 'center')
        self._log.extend(self.credentials.redact(line) for line in self.log_file.previous)
        self._push('[center] 客户端已启动；日志按次保存在本机')
        from .center_runtime.history import History
        self.history = History(self)
        self.runtime = Controller(self)
        threading.Thread(target=self._watchdog, name="center-watchdog",
                         daemon=True).start()

    # ------------------------------------------------------------ 配置
    def config(self) -> dict:
        saved = {}
        try:
            saved = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        cfg = dict(DEFAULTS)
        cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
        if not saved.get("_artist_conflict_continue_setting_v2"):
            cfg["ignore_artist_conflicts_and_continue"] = True
        for language in ("zh", "en"):
            key = f"nl_{language}_concurrency"
            if key not in saved:
                cfg[key] = saved.get("concurrency", cfg[key])
        if "artist_conflict_policy" not in saved and saved.get("ignore_artist_conflicts"):
            cfg["artist_conflict_policy"] = "ignore"
        cfg["ignore_artist_conflicts"] = cfg["artist_conflict_policy"] == "ignore"
        cfg.update(hosting_mode='passive',wait=False,idle_timeout=0)
        return cfg

    def save_config(self, **kw) -> dict:
        cfg = self.config()
        setup = cfg.get("task_setup") or {}
        if "task_setup" not in kw and setup and setup.get("identity") == self.identity_key():
            from .center_runtime.task_setup import model_fields
            if any(kw.get(k) is not None and kw[k] != cfg[k] for k in model_fields(setup["rows"])):
                raise ValueError("请在任务快速配置助手中解锁并重新配置模型、精度或模型来源")
        for key in DEFAULTS:
            if key not in kw:
                continue
            val = kw[key]
            if val is None:
                continue
            # 空串当"没填"。页面把输入框清空（或表单还没灌进草稿）时不该把
            # 配置清成空——`tag_url` 变成空串，build_cmd 会拼出 `--url ""`，
            # worker 跑起来必然失败，而报错里只看得到"请求失败"。
            # extra_args / cmd_template 的空是有意义的（清空），不在此列。
            if key in _NON_EMPTY and isinstance(val, str) and not val.strip():
                continue
            cfg[key] = val
        if kw.get("artist_conflict_policy") is None and kw.get("ignore_artist_conflicts") is not None:
            cfg["artist_conflict_policy"] = "ignore" if kw["ignore_artist_conflicts"] else "pause"
        if cfg["artist_conflict_policy"] not in ("force", "pause", "ignore"):
            raise ValueError("画师冲突处理方式无效")
        if type(cfg["ignore_artist_conflicts_and_continue"]) is not bool:
            raise ValueError("画师冲突自动继续必须是布尔值")
        cfg["ignore_artist_conflicts"] = cfg["artist_conflict_policy"] == "ignore"
        cfg.update(execution_config(cfg))
        cfg.update(hosting_mode='passive',wait=False,idle_timeout=0)
        cfg.update(network_config(cfg))
        cfg.update(download_network.config(cfg))
        cfg["guard"] = bool(cfg.get("guard", True))
        raw_guard = cfg.get("guard_policy")
        if raw_guard is not None and not isinstance(raw_guard, dict):
            raise ValueError("硬件保护参数格式不正确")
        cfg["guard_policy"] = normalize_guard_policy(raw_guard or {})
        if cfg["guard"] and cfg["guard_policy"]:
            from ..config import DEFAULT_TIERS, ConfigError, load_ops, load_tier_table
            try:
                base = load_ops(load_tier_table(DEFAULT_TIERS)).guard_policy()
            except ConfigError:
                base = GuardPolicy()
            resolve_guard_policy(cfg["guard_policy"], base=base)
        cfg["_artist_conflict_continue_setting_v2"] = True
        write_bytes(self.cfg_path, json.dumps(cfg, ensure_ascii=False, indent=2).encode("utf-8"))
        return cfg

    def configure(self, **kw) -> dict:
        with self.runtime.lock:
            if getattr(self, 'task_setup', None) and self.task_setup.running:
                raise CenterError("正在配置本次任务，请等待加载检查结束")
            if self.runtime.active or self.runtime.preparing or self.running or self.history.running:
                raise CenterError("请先停止或退出托管，再修改本机配置")
            token, remember = kw.pop("hf_token", None), kw.pop("remember_hf", None)
            self.save_config(**kw)
            if token is not None or remember is not None:
                self.credentials.update(token, remember)
        return self.snapshot()

    def configure_native_cache(self, *, input_cache_enabled: bool,
                               prefix_cache_enabled: bool) -> dict:
        from .center_runtime.native_cache import (
            NativeCacheUnavailable, apply, supported,
        )

        settings = {
            "input_cache_enabled": input_cache_enabled,
            "prefix_cache_enabled": prefix_cache_enabled,
        }
        if any(type(value) is not bool for value in settings.values()):
            raise CenterError("Native 缓存开关必须是布尔值")
        live = False
        with self.runtime.lock:
            cfg = self.config()
            if not supported(cfg):
                raise CenterError("缓存开关仅适用于本机 Native 引擎的 Torii 模型")
            if not self.runtime.preparing:
                try:
                    apply(cfg["tag_url"], settings)
                    live = True
                except NativeCacheUnavailable:
                    # worker 可能正处在分片间的模型卸载窗口；保存值，
                    # 新 Native 服务启动时会再应用这组设置。
                    pass
                except (RuntimeError, ValueError) as exc:
                    raise CenterError(str(exc)) from exc
            self.save_config(**settings)
        return {"state": self.snapshot(), "live": live}

    def duty_feedback(self):
        from ..storage.atomic import read_json
        feedback = read_json(self.dir / 'duty-feedback.json') if self.running else None
        if feedback and feedback.get('at', 0) >= self._spawn_at:
            return feedback

    def progress(self, *, include_stopped=False) -> dict:
        # current 文件保留给续做、交付记录和本地探测；待机时不当实时进度上报。
        if not self.running and not include_stopped:
            return {}
        try:
            root = Path(self.config()["out_dir"]).resolve()
            current = root / '.fox-current.json'
            meta = json.loads(current.read_text(encoding='utf-8'))
            path = (root / meta['directory']).resolve()
            path.relative_to(root)
            from ..center_runtime.progress import read
            data = read(path / ".fox-progress", since=meta.get('started_at', 0))
            if data.get('updated_at'):
                data['updated_ago_s'] = round(max(0, time.time() - data['updated_at']), 1)
            from ..storage.atomic import read_json
            transfer = read_json(path / ".fox-download-progress.json")
            transfer_updated = transfer.get('updated_at') if isinstance(transfer, dict) else None
            started_at = meta.get('started_at', 0)
            if (isinstance(transfer_updated, (int, float)) and isinstance(started_at, (int, float))
                    and transfer_updated >= started_at):
                done_bytes = transfer.get('done_bytes', 0)
                total_bytes = transfer.get('total_bytes', 0)
                if (isinstance(done_bytes, int) and done_bytes >= 0
                        and isinstance(total_bytes, int) and total_bytes >= 0):
                    data.update(download_done_bytes=done_bytes, download_total_bytes=total_bytes,
                                download_updated_ago_s=round(max(0, time.time() - transfer_updated), 1))
                    data['download_ready'] = transfer.get('ready') is True
            prefetch = read_json(root / '.fox-prefetch.json')
            if (isinstance(prefetch, dict)
                    and prefetch.get('status') in ('downloading', 'ready', 'failed', 'interrupted')
                    and all(isinstance(prefetch.get(key), str)
                            for key in ('lease_id', 'repo', 'package', 'directory'))):
                prefetch_dir = (root / prefetch['directory']).resolve()
                if prefetch_dir.is_relative_to(root):
                    prefetch_progress = read_json(prefetch_dir / '.fox-prefetch-download-progress.json')
                    download_done = prefetch_progress.get('done_bytes') if isinstance(prefetch_progress, dict) else None
                    download_total = prefetch_progress.get('total_bytes') if isinstance(prefetch_progress, dict) else None
                    download_updated = prefetch_progress.get('updated_at') if isinstance(prefetch_progress, dict) else None
                    prefetch_data = {key: prefetch[key] for key in ('lease_id', 'repo', 'package', 'status')}
                    if (isinstance(download_updated, (int, float))
                            and download_updated >= prefetch.get('started_at', 0)
                            and type(download_done) is int and download_done >= 0
                            and type(download_total) is int and download_total >= 0):
                        prefetch_data.update(download_done_bytes=download_done,
                                             download_total_bytes=download_total)
                    if isinstance(download_updated, (int, float)):
                        prefetch_data['download_updated_ago_s'] = round(max(0, time.time() - download_updated), 1)
                    data['prefetch'] = prefetch_data
            return {**data, **{k: meta[k] for k in ('lease_id', 'repo', 'package', 'package_index') if k in meta}}
        except (OSError, ValueError, TypeError, KeyError):
            return {}

    # ------------------------------------------------------------ 身份
    def identity(self) -> dict:
        try:
            data = json.loads(self.worker_cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        # secret 不回给页面：页面上没有一处需要它，回显只是多一个泄漏点。
        return {k: data.get(k) for k in
                ("user_id", "device_id", "server", "server_id", "beat_interval")
                if data.get(k) not in (None, "")}

    def _env(self, execution: dict | None = None) -> dict:
        env = dict(os.environ)
        # 停止信号只交给运行任务的进程，登录不继承上一轮的停止请求。
        env.pop("FOXLABEL_STOP_FILE", None)
        env["FOXLABEL_WORKER_CONFIG"] = str(self.worker_cfg)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUNBUFFERED"] = "1"
        local = self.config()
        env['FOXLABEL_LOCAL_COMPLETE'] = '0' if local['auto_upload'] else '1'
        env['FOXLABEL_ARTIST_CONFLICT_POLICY'] = local['artist_conflict_policy']
        env['FOXLABEL_IGNORE_ARTIST_CONFLICTS'] = '1' if local['ignore_artist_conflicts'] else '0'
        # 子进程的 print 走 locale 编码（Windows 上是 cp936），而管道那头我们
        # 按 UTF-8 解 —— 不钉死这一项，页面日志里的中文全是"�"。
        env["PYTHONIOENCODING"] = "utf-8"
        if token := self.credentials.effective_token():
            env["HF_TOKEN"] = token
        cfg = execution if execution is not None else (self.runtime.resolved or self.config())
        env.update(network_environment(self.identity().get('server') or local['server'], local))
        env.update(download_network.environment(local))
        env["TAGGER_DL_CONNS"] = str(cfg.get("download_conns",4))
        env["FOXLABEL_CDN_PROBE"] = "1" if cfg.get("cdn_probe",True) else "0"
        guard_policy = normalize_guard_policy(
            cfg.get("guard_policy") if isinstance(cfg.get("guard_policy"), dict)
            else (local.get("guard_policy") if isinstance(local.get("guard_policy"), dict) else {})
        )
        from ..center_runtime.nl_execution import ENV_CLIENT, ENV_CONFIG, client_settings
        env[ENV_CLIENT] = json.dumps({
            **client_settings(cfg),
            "guard": bool(cfg.get("guard", local.get("guard", True))),
            "guard_policy": guard_policy,
        })
        env.pop(ENV_CONFIG, None)
        if execution is not None and cfg.get("lease_execution"):
            from .center_runtime.config import EXECUTION_DEFAULTS
            keys = {*EXECUTION_DEFAULTS, "tag_url", "out_dir"}
            settings = {k: cfg[k] for k in keys}
            setup = local.get("task_setup") or {}
            if setup.get("identity") == self.identity_key():
                settings["task_setup"] = setup
            env[ENV_CONFIG] = json.dumps(settings)
        return env

    def identity_key(self):
        ident = self.identity()
        return [ident.get(k, "") for k in ("server", "user_id", "device_id")]

    # ------------------------------------------------------------ 登录
    def login(self, server: str, user_id: str, secret: str = "", **network) -> dict:
        from ..config import ConfigError
        if getattr(self, 'leases', None) and self.leases.running:
            raise CenterError('正在释放租约，请等待服务器确认')
        server = (server or "").strip().rstrip("/")
        user_id = (user_id or "").strip()
        if not server:
            raise CenterError("要填调度中心地址（例：http://1.2.3.4:31831）")
        if not user_id:
            raise CenterError("要填姓名/ID：服务端按它记账，也是你取回工位的唯一依据")
        if self.running or self.runtime.active or self.history.running:
            raise CenterError("正在跑的时候不能换身份，先停止")
        try:
            policy = network_config({**self.config(), **{k: v for k, v in network.items() if v is not None}})
        except ValueError as exc:
            raise CenterError(str(exc)) from exc
        # 登录失败也保留选定连接方式，用户修正代理后可沿用待确认的设备身份。
        self.save_config(**policy)

        argv = [sys.executable, "-m", "tagger.fox_worker", "login",
                "--server", server, "--user-id", user_id]
        if secret.strip():
            argv += ["--secret", secret.strip()]
        env = self._env()
        env.update(network_environment(server, policy))
        env["FOXLABEL_REGISTER_ONLY"] = "1"
        try:
            # encoding 必须和 _env 里的 PYTHONIOENCODING 对齐：子进程按 UTF-8 写，
            # 这边却按 locale(cp936) 读，中文会解码失败或变成乱码。
            proc = subprocess.run(argv, cwd=str(ROOT), env=env,
                                  capture_output=True, text=True, timeout=60,
                                  encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            # 不捕获的话这里冒到 HTTP 层就是 500，页面只说"服务器错误"，
            # 而真实原因（地址填错、网络黑洞）谁都看不出来。
            raise CenterError("登录超时（60s 没有应答）：检查地址和网络") from exc
        except OSError as exc:
            raise CenterError(f"起不了 worker：{exc}") from exc
        for line in (proc.stdout or "").splitlines():
            self._push(f"[login] {line}")
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            message = next((line for line in detail if line.startswith("[X] ")),
                           detail[-1] if detail else f"登录失败（退出码 {proc.returncode}）")
            raise CenterError(message)

        identity = self.identity()
        if not identity.get("device_id"):
            raise CenterError("登录未完成：未保存本机设备身份，请重新连接")
        self.save_config(server=server, user_id=user_id)
        # 身份换了，旧看板已经不是这台设备的事，别让缓存继续显示上一个人的租约。
        self._board_cache.clear()
        if self.config()['auto_start_on_connect']:
            try:
                self.start(request_start=False)
            except (CenterError, ValueError, ConfigError) as exc:
                self.runtime.error = self.credentials.redact(str(exc))
                self._push('[center] 已连接，但自动接单未启动：' + str(exc))
        return identity

    def logout(self) -> dict:
        """断开：停用当前身份，保留本机凭据供下次连接沿用。

        worker.json 移为本机保存的凭据，页面只读活动身份；重新登录成功才恢复。
        密钥和设备号不变，严格认证和同名其他设备都不会被一次断开影响。
        """
        with self._lock:
            if getattr(self, 'leases', None) and self.leases.running:
                raise CenterError('正在释放租约，请等待服务器确认')
            if self.running or self.runtime.active or self.history.running:
                raise CenterError("正在跑，先停止再断开")
            try:
                self.worker_cfg.replace(saved_path(self.worker_cfg))
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise CenterError(f"无法停用本机身份：{self.worker_cfg}（{exc}）") from exc
            self._board_cache.clear()
        return self.snapshot()

    # ------------------------------------------------------------ 跑
    def build_cmd(self, cfg: dict | None = None) -> str:
        """worker 的 `--cmd`。占位符 {shard} {out} 由 worker 替换。

        引号是必须的：worker 用 `str.format` + `shell=True` 起子进程，路径里有空格
        （Windows 用户名很常见）不加引号就会断成两条命令。
        """
        cfg = cfg or self.config()
        if cfg.get("cmd_template"):
            return str(cfg["cmd_template"])
        extra = str(cfg.get("extra_args") or "").strip()
        return (
            f'"{sys.executable}" -m tagger.cli client '
            f'--shard "{{shard}}" --out-dir "{{out}}" '
            f'--progress-file "{{out}}/.fox-progress"'
            + (f" {extra}" if extra else "")
        )

    def start(self, *, request_start=True, force_continue=False, **kw) -> dict:
        # 快照放在锁外：snapshot 会去问一次调度中心（连不上最长 6s），
        # 持锁做这件事会把收日志的线程一起堵住，日志全堆在管道里。
        with self.runtime.lock:
            if getattr(self, 'task_setup', None) and self.task_setup.running:
                raise CenterError("正在配置本次任务，请等待加载检查结束")
            if getattr(self, 'leases', None) and self.leases.running:
                raise CenterError('正在释放租约，请等待服务器确认')
            if force_continue and self.runtime.active and not self.runtime.session:
                raise CenterError('请先停止当前任务，再强制继续由中心接单')
            if not self.runtime.active:
                if self.runtime.preparing or self.runtime.stopping:
                    raise CenterError("请等待探测或上一轮停止结束")
                if self.history.running:
                    raise CenterError("请等待历史检查结束")
                token, remember = kw.pop("hf_token", None), kw.pop("remember_hf", None)
                if force_continue:
                    kw['hosting_mode'] = 'passive'
                self.save_config(**kw)
                if token is not None or remember is not None:
                    self.credentials.update(token, remember)
                self._restarts = 0
                self._next_spawn = 0.0
                self.save_config(wanted=True)
                try:
                    self.runtime.start(request_start=request_start, **({'force': True} if force_continue else {}))
                except Exception:
                    self.save_config(wanted=False)
                    raise
            elif request_start and self.runtime.session:
                self.runtime.resume(**({'force': True} if force_continue else {}))
        return self.snapshot()

    def _spawn(self, cfg: dict) -> None:
        """按配置把一个 worker 子进程拉起来。**调用方必须已持有 self._lock**。

        抽出来是为了让看门狗复用：手动点和自动拉起走同一条路径，就不会出现
        "点开始能跑、自动拉起少传一个参数"这种只在半夜发作的差异。
        """
        mode = str(cfg.get("mode") or "")
        if mode not in MODES:
            # mode 是直接拼进命令行的，白名单是唯一的把关处。
            raise CenterError(f"产出模式只能是 {' / '.join(MODES)}，现在是 {mode!r}")
        try:
            Path(cfg["out_dir"]).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # 盘符不存在 / 没权限是最常见的操作错误，得说清是哪个目录。
            raise CenterError(f"产物目录建不出来：{cfg['out_dir']}（{exc}）") from exc
        argv = [sys.executable, "-m", "tagger.fox_worker", "run",
                "--out", cfg["out_dir"], "--cmd", self.build_cmd(cfg)]
        interval = _num(cfg.get("interval"))
        if interval > 0:
            argv += ["--interval", f"{interval:g}"]
        # 长驻等待：池子空了不退出，隔一会儿再问。页面上点一次「开始」就
        # 一直挂着等派工，而不是干完手上的就变成「已停止」。
        if cfg.get("wait"):
            argv.append("--wait")
        idle = _num(cfg.get("idle_timeout"))
        if idle > 0:
            argv += ["--idle-timeout", f"{idle:g}"]
        max_pkgs = int(_num(cfg.get("max_packages")))
        if max_pkgs > 0 and not self.runtime.session:
            argv += ["--max-packages", str(max_pkgs)]
        # 下载口径：worker 自己按这两个参数决定分段并发与 CDN 选优。
        # 不在命令行里传时 worker 有同样的默认值（4 连接 + 选优），这里传是因为
        # 页面允许改；clamp 在 worker 里也有一份，两边各兜一次。
        conns = int(_num(cfg.get("download_conns")))
        if conns >= 1:
            argv += ["--download-conns", str(max(1, min(16, conns)))]
        if not cfg.get("cdn_probe", True):
            argv.append("--no-cdn-probe")
        if cfg.get("auto_upload", True):
            argv.append("--auto-upload")
        # 分项意愿（2026-11-12）。服务端认五值：both|tag|nl|pref-tag|pref-nl。
        # 两个概念必须分开，否则会申报一个"我做不出"的意愿：
        #   产出模式 mode  = **能力**，硬约束（client 按它决定跑哪套模型）
        #   派工倾向 pref  = **优先级**，软约束（只影响服务端排序）
        # 组合规则：
        #   mode=both → 直接采用 pref（"" = 不传，老口径"都做"）
        #   mode=tag  → 只能是 tag；pref 若指向 nl 那侧则**报错**，不静默改写
        #   mode=nl   → 只能是 nl；同上
        pref = str(cfg.get("parts_pref") or "").strip().lower()
        if pref not in PARTS_PREFS:
            raise CenterError(
                f"派工倾向只能是 {'/'.join(p or '不挑' for p in PARTS_PREFS)}，现在是 {pref!r}")
        if mode in ("tag", "nl"):
            # 与能力相反的一侧：接了也产不出内容，只会白下载 1.8G。
            # 页面会在 mode≠both 时禁掉这个下拉框，走到这里说明是手改了
            # center.json —— 报错比悄悄改成 mode 更好查。
            if pref and not pref.endswith(mode):
                raise CenterError(
                    f"产出模式是「只出 {mode}」，派工倾向却指向 {pref}；"
                    f"这样接到的片本侧产不出内容。把倾向改成「不挑」或 {mode}。")
            parts_arg = mode
        else:
            parts_arg = pref
        if parts_arg:
            argv += ["--parts", parts_arg]
        self._argv = argv
        self._push(f"[center] 启动：{' '.join(argv)}")
        (self.dir / "stop-request").unlink(missing_ok=True)
        (Path(cfg['out_dir']) / '.fox-current.json').unlink(missing_ok=True)
        env = self._env(cfg)
        env['LULYNX_CENTER_DUTY_CONFIG'] = str(self.cfg_path.resolve())
        if self.runtime.active:
            env['LULYNX_CENTER_GUARD_SESSION'] = self.runtime.guard_session
        env["FOXLABEL_STOP_FILE"] = str(self.dir / "stop-request")
        env['FOXLABEL_KEEP_LEASES_ON_STOP'] = '1'
        env["FOXLABEL_DRAIN_FILE"] = str(self.dir / "drain-request")
        env['FOXLABEL_HEARTBEAT_DIR'] = str(self.dir / 'heartbeats')
        env['FOXLABEL_RECYCLE_MODELS'] = '1' if self.runtime.active and cfg['inference_source'] == 'local' else '0'
        env['FOXLABEL_TOTALS_FILE'] = str((self.dir / 'totals.sqlite3').resolve())
        # 独立进程组：停止时要连 worker 起的孙进程（真正在打标、写产物的那个）
        # 一起收，否则"已停止"只是杀掉了父进程，见 _kill_tree。
        extra = {} if os.name == "nt" else {"start_new_session": True}
        from ..center_runtime.resident_client import ENV as RESIDENT_DIR
        from tempfile import TemporaryDirectory
        resident = getattr(self.runtime, "resident", None) if cfg.get("lease_execution") else None
        channel = TemporaryDirectory(prefix="tagger-native-") if resident else None
        env.pop(RESIDENT_DIR, None)
        if channel:
            env[RESIDENT_DIR] = channel.name
        try:
            self._proc = spawn_owned(
                argv, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", bufsize=1, **extra)
        except OSError as exc:
            self._proc = None
            if channel:
                channel.cleanup()
            raise CenterError(f"worker 起不来：{exc}") from exc
        self._started_at = time.time()
        self._spawn_at = time.time()
        self._last_rc = None
        threading.Thread(target=self._pump, args=(self._proc, resident, channel),
                         name="center-log", daemon=True).start()

    def stop(self, report: bool = True) -> dict:
        self.runtime.stop()
        return self.snapshot() if report else {}

    def _stop_worker(self, *, graceful: bool = True) -> None:
        """停止执行并保留租约；明确释放由 LeaseControl 在停写后通知中心。"""
        with self._lock:
            # 用户明确要停：先撤"想跑"，_pump 收尾时就不会把它当成崩溃再拉起来。
            self._wanted = False
            self._next_spawn = 0.0
            proc = self._proc
            if proc is not None:
                # 先把引用摘掉：收日志的线程随后收尾时不再认领它，退出码由这里记。
                self._proc = None
                self._push("[center] 停止：保留当前包及预取包，48 小时内可继续" if graceful
                           else "[center] 模型故障：终止 worker，保留租约等待恢复")
        if proc is not None:
            # 终止过程**不持锁**：wait 期间收日志的线程要继续读管道，否则子进程
            # 输出一多就会写满管道缓冲区，双双卡到超时。
            if graceful:
                rc = self._terminate(proc)
            else:
                _kill_tree(proc.pid, force=True)
                try:
                    rc = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    rc = None
            with self._lock:
                self._last_rc = rc
                if rc is None and proc.poll() is None:
                    self._proc = proc
                # 停止期间可能完成回传，重新读取中心的租约状态。
                self._board_cache.clear()

    def _terminate(self, proc: subprocess.Popen) -> int | None:
        """收掉 worker **和它的整棵进程树**。

        为什么不能只 terminate 直接子进程：worker 用 `shell=True` 起 `--cmd`，
        真正在打标、往产物目录写文件的是**孙进程**。杀掉 worker 之后孙进程
        还活着，页面上写着"已停止"、盘上却在继续长文件——两边都是实话，
        只是看的不是同一个东西。所以这里按进程组/进程树一起收。
        """
        write_bytes(self.dir / "stop-request", b"stop")
        try:
            return proc.wait(timeout=75)
        except subprocess.TimeoutExpired:
            self._push("[center] 等待停止与部分回传超时，终止进程树；租约及本机产物保留")
            _kill_tree(proc.pid)
            try:
                # kill 之后必须再 wait：否则句柄挂着（Windows 上尤其），
                # 而且这一轮的退出码就没人记了。
                return proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                return None

    def _pump(self, proc: subprocess.Popen, resident=None, channel=None) -> None:
        """收 stdout。页面靠它看进度，别在这里做任何会抛的事。"""
        try:
            from ..center_runtime.resident_client import WAKE
            for line in proc.stdout or []:
                if channel and line.rstrip() == WAKE:
                    resident.respond(Path(channel.name))
                    continue
                self._push(line.rstrip("\n"))
        finally:
            if channel:
                channel.cleanup()
            # 用 wait() 而不是 poll()：管道读到头时进程往往还没被回收，
            # poll() 会返回 None —— 退出码就丢了，页面「上次退出码」永远空白，
            # worker 崩了也看不出来。
            try:
                rc = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                rc = proc.poll()
            with self._lock:
                if self._proc is proc:
                    self._last_rc = 0 if rc == EXIT_RELOAD else rc
                    self._proc = None
                    self._push('[center] 分片执行进程已退出，托管继续管理 Native 服务' if rc == EXIT_RELOAD and resident
                               else '[center] 分片执行进程已退出，准备释放显存' if rc == EXIT_RELOAD
                               else f"[center] 进程结束，退出码 {rc}")
                    self._schedule_restart(rc)

    def _schedule_restart(self, rc: int | None) -> None:
        """子进程结束了：判断要不要自动拉起，并排下一次的时间。**调用方持锁**。

        三种情况按原样停：
          * 用户点过停止（_wanted 已撤）；
          * 配置里关了看门狗；
          * 退出码属于"重启也救不了"的那几类（配置错、认证失效、连续失败停手）。
        其余（崩溃、被系统杀掉、网络异常退出）一律按退避重拉，退避 3→60s。
        """
        self._next_spawn = 0.0
        if not self._wanted:
            return
        if rc == EXIT_RELOAD and self.runtime.active:
            self._restarts = 0
            self._next_spawn = time.time() + 0.1
            self._push('[center] 切换分片：自动续接，保留已下载文件')
            return
        if not self.config().get("watchdog", True):
            return
        if rc == 0:
            self._wanted = False
            return
        if rc in FATAL_RC:
            self._wanted = False
            self._push(f"[center] 看门狗：退出码 {rc} 需要人工处理，不再自动拉起")
            return
        # 上一个进程跑够久就说明它是健康的，退避归零——偶发崩溃不该越滚越慢。
        if self._spawn_at and time.time() - self._spawn_at > HEALTHY_SECONDS:
            self._restarts = 0
        delay = min(RESTART_MAX, RESTART_BASE * (2 ** min(self._restarts, 5)))
        self._restarts += 1
        self._next_spawn = time.time() + delay
        self._push(f"[center] 看门狗：{delay:.0f}s 后自动拉起（第 {self._restarts} 次）")

    def _watchdog(self) -> None:
        """后台每秒看一眼：该在跑却不在跑、且已到点，就重新拉起。

        只在"用户希望它在跑"时才动手，所以点过停止的机器不会被反复拉起
        （那会变成怎么点都停不下来的怪物）。
        """
        while True:
            time.sleep(WATCHDOG_TICK)
            try:
                self.runtime.tick()
            except Exception as exc:
                self._push(f"[center] 状态更新失败：{exc}")
            with self._lock:
                if not self._wanted or not self._next_spawn:
                    continue
                if self.running or time.time() < self._next_spawn:
                    continue
                managed = self.runtime.active
                if not managed:
                    self._next_spawn = 0.0
                    try:
                        self._spawn(self.config())
                    except CenterError as exc:
                        self._push(f"[center] 看门狗：拉不起来（{exc}），30s 后再试")
                        self._next_spawn = time.time() + 30.0
            if managed:
                try:
                    self.runtime.recover()
                except ValueError as exc:
                    self._push(f"[center] 恢复失败：{exc}")

    def _push(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            line = self.credentials.redact(line) if hasattr(self, "credentials") else line
            self._log.append(f"[{stamp}] {line}" if not line.startswith("[") else line)
            try:
                self.log_file.append(line)
            except OSError as exc:
                self._log.append(f'[center] 日志写入失败：{exc}')

    # ------------------------------------------------------------ 状态
    @property
    def running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def brief(self) -> dict:
        """托管时复用真实轮询状态；未托管时观察只读状态请求。"""
        ident = self.identity()
        linked = bool(ident.get("server") and ident.get("user_id")
                      and ident.get("device_id"))
        session = self.runtime.session
        if linked and not (self.runtime.active and session and not session.closed):
            self._status_call(timeout=2.5)
        connection = self.connection_snapshot() if linked else None
        from .center_runtime.artist_review import notice
        review_notice = notice(self) if linked else None
        if self.running and not (review_notice and review_notice.get('automatic_ignored')):
            review_notice = None
        return {
            "linked": linked,
            "artist_review": review_notice,
            "online": bool(connection and connection['status'] == 'online'),
            "running": self.running,
            "user_id": ident.get("user_id") or "",
            "reason": connection['label'] if connection else '',
            "connection": connection,
        }

    def connection_snapshot(self):
        session = self.runtime.session
        if self.runtime.active and session and not session.closed:
            return session.snapshot()['connection']
        return self._connection.snapshot()

    def board(self) -> dict:
        """只读看板：直接问调度中心要这台设备的租约。**不触发派工**。

        3 秒内复用上一次结果：这个函数被每个接口的返回值带着走，而它要打一次
        远端 HTTP。缓存只是"别让点按钮时陪等等"，永远不会用来做决定。
        """
        return self._board_cache.get(self._board_identity, self._board_fetch)

    def _board_identity(self):
        try:
            data = json.loads(self.worker_cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        return tuple(data.get(k) for k in ("server", "user_id", "device_id", "secret"))

    def _status_call(self, timeout: float) -> tuple[int, dict] | None:
        """拿本机凭据打一次只读的 `/api/v1/status`。

        返回 (状态码, 内容)；连都没连上（网络层）返回 None。
        没登录过也返回 None —— 调用方自己用 identity 区分"没配"与"连不上"。
        """
        ident = self.identity()
        server = ident.get("server") or self.config().get("server")
        if not (server and ident.get("user_id") and ident.get("device_id")):
            return None
        try:
            body = json.loads(self.worker_cfg.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            body = {}
        identity_key = (server, body.get('user_id'), body.get('device_id'), body.get('secret'))
        if identity_key != self._connection_identity:
            from .center_runtime.connection import ConnectionHealth
            self._connection, self._connection_identity = ConnectionHealth(), identity_key
        connection = self._connection
        try:
            from ..center_runtime.transport_http import post as center_post
            resp = center_post(f"{server.rstrip('/')}/api/v1/status",
                               json={"user_id": body.get("user_id"),
                                     "device_id": body.get("device_id"),
                                     "secret": body.get("secret")},
                               timeout=timeout, values=self.config())
            try:
                data = resp.json() if resp.content else {}
            except ValueError:
                resp.raise_for_status()
                raise
            if resp.status_code != 200:
                detail = (data.get('error') or data.get('detail')) if isinstance(data, dict) else ''
                connection.failure(httpx.HTTPStatusError(
                    f'中心返回 HTTP {resp.status_code}：{detail or resp.reason_phrase}',
                    request=resp.request, response=resp), self.credentials.redact)
                return resp.status_code, data if isinstance(data, dict) else {}
            if not isinstance(data, dict):
                raise ValueError('调度中心状态响应格式错误')
        except (httpx.HTTPError, ValueError) as exc:
            connection.failure(exc, self.credentials.redact)
            return None
        connection.success()
        return resp.status_code, data

    def _board_fetch(self) -> dict:
        ident = self.identity()
        if not (ident.get("server") and ident.get("user_id") and ident.get("device_id")):
            return {"ok": False, "reason": "还没连接"}
        got = self._status_call(timeout=6.0)
        if got is None:
            return {"ok": False, "retryable": True, "reason": "状态同步暂时失败，正在重试"}
        code, data = got
        if code == 401:
            return {"ok": False, "reason": "凭据失效：让管理员重签 secret，再填一次"}
        if code != 200:
            return {"ok": False, "retryable": code in (408, 425, 429) or code >= 500,
                    "reason": f"HTTP {code}"}
        data["ok"] = True
        # 池子余量（SPEC-parts §7）：新服务端在 status 里直接给了 parts；
        # 老服务端没有，就单独问一次 pool。两次任一失败都不影响看板本身——
        # 顶部那三个数字是"要不要去补"的参考，不能因为它连不上就把租约也藏了。
        if not isinstance(data.get("parts"), dict):
            data["parts"] = self._pool_fetch() or {}
        return data

    def _pool_fetch(self) -> dict | None:
        """问服务端「池子还剩多少」。不需要身份，也不需要包名。"""
        ident = self.identity()
        server = ident.get("server") or self.config().get("server")
        if not server:
            return None
        try:
            from ..center_runtime.transport_http import post as center_post
            resp = center_post(f"{server.rstrip('/')}/api/v1/pool", json={}, timeout=6.0, values=self.config())
            if resp.status_code != 200:
                return None
            got = resp.json()
        except (httpx.HTTPError, ValueError):
            return None
        return got.get("parts") if isinstance(got, dict) else None

    def snapshot(self) -> dict:
        cfg = self.config()
        board = self.board()
        from ..center_runtime.totals import read as read_totals
        totals = read_totals(self.dir / 'totals.sqlite3')
        if totals is not None:
            self._totals = totals
        from ..center_runtime.lease_state import snapshot as heartbeat_snapshot
        from ..center_runtime.delivery_state import snapshot as delivery_snapshot
        from ..fox_worker import client_version
        from .center_runtime.lease_downloads import for_leases
        from ..center_runtime.transport_routes import snapshot as transport_snapshot
        leases = board.get('leases') or []
        progress = self.progress(include_stopped=bool(leases))
        delivery = delivery_snapshot(cfg['out_dir'])
        return {
            "client_version": client_version(),
            "task_setup_fields": self.setup_fields(cfg),
            "running": self.running,
            "last_rc": self._last_rc,
            # 看门狗状态：页面拿它区分"被停了"和"崩了正在等重启"
            "watchdog": {
                "on": bool(cfg.get("watchdog", True)),
                "wanted": self._wanted,
                "restarts": self._restarts,
                "next_in": (round(max(0.0, self._next_spawn - time.time()))
                            if self._next_spawn else None),
            },
            "uptime_s": round(time.time() - self._started_at, 1) if self.running else 0,
            "config": {k: v for k, v in cfg.items() if k not in ("wanted", "cmd_template")},
            "credentials": self.credentials.snapshot(),
            "runtime": self.runtime.snapshot(),
            "connection": self.connection_snapshot() if self.identity().get('device_id') else None,
            "transport": transport_snapshot(self.identity().get('server') or cfg['server'], cfg),
            "history": {"running": self.history.running, "status": self.history.status, "message": self.history.message},
            "progress": progress if self.running else {},
            "lease_downloads": for_leases(leases, progress, delivery, self.running),
            "totals": dict(self._totals),
            "live_duty": self.duty_feedback(),
            "delivery": delivery,
            "cmd": self.build_cmd(cfg),
            "identity": self.identity(),
            "board": board,
            "heartbeat": heartbeat_snapshot(self, board.get('leases') or []),
            'release': self.leases.snapshot() if getattr(self, 'leases', None) else None,
            "log": list(self._log)[-120:],
            "log_path": str(self.log_file.path),
        }

    def setup_fields(self, cfg):
        setup = cfg.get("task_setup") or {}
        if setup.get("identity") != self.identity_key():
            return []
        from .center_runtime.task_setup import model_fields
        return list(model_fields(setup["rows"]))

    def shutdown(self) -> None:
        try:
            if getattr(self, 'task_setup', None):
                self.task_setup.cancel.set()
            wanted = self.runtime.active
            self.stop(report=False)   # 退出路径上没人看快照，别再等一次远端
            self.save_config(wanted=wanted)
        except Exception:      # noqa: BLE001 - 退出路径上不许再抛
            pass

    def restore(self):
        cfg = self.config()
        if cfg["wanted"] and cfg["resume_on_startup"]:
            try:
                self.start(request_start=False)
            except (CenterError, ValueError) as exc:
                self._push(f"[center] 自动恢复失败：{exc}")


CENTER = Center()
