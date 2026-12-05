# lulynx 调度中心 AI 管理接口

管理员在服务器网页顶部点击「AI 接口」，创建独立密钥。可以选择仅查询或查询及操作，设置1～365天有效期，随时撤销。密钥只显示一次，不使用 SSH 密码或网页口令。

支持远程 MCP Streamable HTTP（JSON 响应，无常驻 SSE）。当前部署地址为 `http://119.28.16.93/mcp`，配置请求头 `Authorization: Bearer <独立密钥>`。客户端须发送 `Accept: application/json, text/event-stream`，协议版本支持2025-06-18与2025-03-26；部分客户端仅允许 HTTPS，需要自行按该客户端的连接要求配置。

支持查询总速度、分包总统计、工作区、完整调度配置、设备、分片占用、离线工单与自动派单状态；操作工具支持自动派单启停、用户预派单与撤销、开始／强制继续／停止、TAG批大小／NL并发调整、并发探测、租约释放、离线工单生成与删除。服务器继续检查租约、冲突、预派要求和本机远程并发授权。AI不获得任意HTTP路径、系统命令、上游密钥或离线成员凭据。

工具和权限以 `tools/list` 返回的列表为准。更新后重新连接 AI 客户端刷新列表。

图片质量抽查同时支持网页顶部「图片抽查」和本地客户端「冲突与决策 → 偏好与结果核验 → 在线图片质量抽查」。本地填写 `/mcp` 地址及本页签发的独立管理员 MCP 密钥；成员密钥不可用。密钥仅驻留本地 Web 服务内存，断开或退出服务即清除。仅查询管理员密钥可以抽查；修改来源需要查询及操作权限。

新增工具：`center_image_review_sources` 查询配置和索引进度，`center_image_review_configure` 设置来源，`center_image_review_packages` 查询当前结果分片，`center_image_review_sample` 抽取图文样本，`center_image_review_image` 返回单张 MCP image。配置示例及取图限制见 [图片抽查说明](../../docs/admin-image-review.md)。

用 `center_nl_language_statistics` 查询仓库的语言策略、实际中英文图片数、目标比例、在途配额和历史统计覆盖率，可传 `repo`。逐图策略下，`next_zh_ratio` 是后续分片的预计中文图片比例。`coverage.complete=false` 表示历史统计尚未齐全，此时按目标比例分配。整包策略下，`next_zh_ratio` 是中文分片抽取概率。

管理员可以在「概览 → NL 中英文配比」设置仓库策略，也可以调用 `center_repository_settings`。以下配置将 30% 设为中文整包抽取概率。

只对特定 ID 使用整包模式时，用 `center_user_language_mode`，参数为 `{"user_id":"指定ID","mode":"package"}`；`mode="follow"` 取消覆盖。`center_nl_language_statistics` 的 `users` 可查询当前用户模式。比例仍使用各仓库设置，不修改其他 ID；已领取与预锁计划保留。外部 SGLang／Marlin 命令的接入说明见 [整包语言模式](../../docs/center-package-language.md)。

```json
{"repo":"MatchaCuratio/Anime-2024Dru768-8M","action":"language","policy":{"enabled":true,"strategy":"package","target_zh_ratio":0.3,"english_model":"torii-gate-0.5"}}
```

`policy` 支持局部更新。`strategy` 可选 `image` 逐图抽取或 `package` 整包抽取。`target_zh_ratio` 为 0～1，默认 0.3，英文为余数。逐图模式结合累计结果与在途配额调整，英文计划至少 20%。整包模式按分片抽取，同一源分片续领沿用首次分配的语言。关闭策略时传 `{"enabled":false}`，其余设置保留。

`english_model` 可选 `torii-gate-0.5`、`qwen3vl-8b` 或 `qwen3vl-8b-abliterated`。逐图模式可传空字符串沿用客户端模型。整包模式默认使用 ToriiGate-0.5 生成英文。指定英文模型需要联网托管客户端上报 `nl_language_plan_v3=true`；整包也可由在握手中声明 `nl_package_plan_v3=true` 的自定义外部命令执行。新计划的中文固定使用 Qwen3-VL 8B 非审查版 `qwen3vl-8b-abliterated`，客户端本机服务可选择 llama.cpp 或 native 引擎。本机托管所需量化模型缺失时任务暂停，模型就绪后继续。历史 v2 租约仍按其保存的旧模型计划执行。

语言策略应用于后续新租约。当前在线租约及预锁保留已有计划，离线工单沿用其原有流程。管理员读取接口为 `GET /admin/v1/nl-language?repo=...`。设置复用 `/admin/v1/scheduling` 的 `action=repository_settings, operation=language, policy=...`。

已回传分片的正文抽查使用 `center_nl_review`，先从 `center_packages` 取得完整仓库与分片 ID：

```json
{"repo":"MatchaCuratio/Anime-2024Dru768-8M","package":"shard-000155.tar","sample_size":10,"seed":0}
```

统计口径是**图片条数**，`target` 读取管理员的仓库目标（未设置时中文 30%、英文 70%）。全量扫描当前分片版本的中心归并正文，相同图片重复回传只计一次，回传文件归档后仍可查数据库快照。`nl_outcomes` 单列成功、排除、失败、缺项和待决正文冲突；`counts`/`ratios` 将成功 NL 分成中文、英文、混合、其他、未知，比例分母为无待决正文冲突的成功 NL。`zh_en_only` 另列仅中英文的比例及其分母，不能将它当作全体图片比例。抽查不改变验收，也不重跑图片；仅当仓库启用自动调节时，后续新任务的语言配额会受累计比例影响。

正文语言为启发式识别：剔除完整画师注入前缀后按字母字符判断，汉字或拉丁字母占比至少 80% 才归入对应项，不足 10 个字母字符为未知；拉丁文字不保证是英语，纯汉字日文也可能被归为中文。`declared_counts` 是生成时声明的语言，`declaration_mismatches` 是明确的中英声明与正文识别相反的数量；应结合真实正文复核，不能把声明直接当作正确语言。

正文样本在符合条件的成功图片中均匀无放回抽取，包含图片 ID、识别和声明语言、正文。`seed` 相同可复现同一快照的抽样，换 seed 可换一批；`sample_size` 为 0～30，0 只统计。`language` 可指定 `zh`、`en`、`mixed`、`other`、`unknown` 筛选样本，不改变全量统计。每条最多展示 6000 字符，超长显示 `truncated` 和原始字符数；MCP 沿用现有密钥字样脱敏。无当前正文快照时返回 `no_current_snapshot`，不能推断为零张或未上传。可审查不等于已核源或已完成：另看 `source_verification_state` 和 `nl_complete`。管理员只读 API 为 `GET /admin/v1/nl-review`，参数相同。

管理员可用 `center_workspace_join` 把已登记成员加入指定工作区。先查询 `center_workspaces` 或 `center_scheduling`，再传入工作区 ID 和用户名，例如 `{"ws_id":"Dru768","user_id":"成员用户名"}`。成员需要先在打标器连接一次中心完成登记。

若只设置某台设备的归属，传入 `{"ws_id":"Dru768","device_id":"设备ID"}`。`user_id` 和 `device_id` 必须且只能提供一项。设备级归属优先于账号归属，设置账号时可从查询结果检查其设备覆盖。切换归属沿用网页规则，后续领片使用新范围，不符合新范围的预锁和预派会重新核对。重复加入同一工作区可安全重试。

画师冲突时，用 `center_devices(device_id)` 读取当前设备 `state.artist_review.image_ids`。用 `center_artist_review(device_id, session_id, request_id, lease_id, policy)` 处理当前分片。`ignore` 保留争议原文并记录，`force` 按画师表备份、重写并补报。重试沿用同一个 request_id。

服务器自动强制注入后仍无法安全处理的分片，使用 `center_artist_review_queue` 查看队列、SSH 目录和未识别前缀；在服务器队列目录中修正 JSONL 后，调用 `center_artist_review_retry(lease_id)` 按中心画师总表重新注入并验收。待处理期间对应分项不会重新派发；失败继续保留队列和锁，成功后解除。

只支持 stdio 的 AI 客户端可使用 `bridge.py`，Python 3.10+，无需额外安装依赖：

```json
{
  "mcpServers": {
    "lulynx_center": {
      "command": "python",
      "args": ["C:/你的目录/mcp/center/bridge.py"],
      "env": {
        "LULYNX_CENTER_MCP_URL": "http://119.28.16.93/mcp",
        "LULYNX_CENTER_MCP_KEY": "填写网页生成的独立密钥"
      }
    }
  }
}
```

创建预派前先查询 `center_packages` 的可派分项。启停和调整调用 `center_device_command` 时，使用最新设备会话ID，给 `request_id` 一个唯一编号，网络重试沿用该编号。生成离线工单后管理员在网页下载，AI只返回工单ID。

`center_scheduling` 查询用户、分组、设备仓库范围、分项指定和租约，帮助区分用户预派、设备指定和离线占用。

撤销尚未领取的用户预派调用 `center_cancel_preassignment`，参数例子：

```json
{
  "ws_id": "Dru768",
  "items": [{"repo": "MatchaCuratio/Anime-2024Dru768-8M", "id": "shard-000027.tar"}],
  "mode": "nl"
}
```

`mode` 可为 `tag`、`nl`、`both`。一个批次最多 500 个分片，任一所选分项已在执行或预锁，整批不修改。已撤销项重复提交返回取消数量 0。撤销保留已回传产物、画师设置、另一侧分项、设备指定、原设备队列、离线工单、仓库权限和工作区默认模板。它不停止设备或暂停总派单；若不希望这些分片再被自动领取，先用 `center_dispatch_control` 设置 `running=false`。

正在执行或预锁的分项走下面的租约释放工具；离线占用走 `center_offline_delete`。目前未开放工作区／仓库增删、设备定向队列清理、结果下载分享和冲突批量处理等网页操作，不能用撤销用户预派代替这些动作。

工作区默认模型与量化要求先用 `center_workspaces` 读取 `preassignment_template`，再调用 `center_workspace_template` 保存完整模板，例如：

```json
{
  "ws_id": "Dru768",
  "action": "save",
  "template": {
    "mode": "nl",
    "config_source": "specified",
    "config": {"nl_model": "torii-gate-0.5", "nl_engine": "llamacpp", "nl_precision": "q6", "concurrency": 4},
    "annotation": {}
  }
}
```

`action: "clear"` 不携带 `template`，清除默认模板及上次派单记忆。模板仅影响后续预派单，已有任务和客户端配置不会被改写。`center_preassign` 与 `center_offline_export` 的 `config` 也支持 TAG 模型/精度、NL 模型/引擎/量化和吞吐参数。设备 `configure` 仍仅支持已授权的并发调整。

模型、量化要求不匹配时等待用户调整。并发及 TAG 批大小是吞吐建议：未授权远程调整时沿用本机值并提示，不阻断接单；已授权时通过原有顺序指令调整。超出本机引擎能力时由客户端按实际能力执行，显示配置值和实际值，不因此中断托管轮询。

每个 HF 仓库可以独立设置执行要求，同一工作区内互不影响。先调用 `center_repositories`（可传 `repo`）查看 `execution_settings.config`，再用 `center_repository_settings` 局部修改，例如：

```json
{
  "repo": "MatchaCuratio/Anime-2024Dru768-8M",
  "action": "update",
  "config": {"nl_model": "torii-gate-0.5", "nl_engine": "native", "nl_precision": "q6", "concurrency": 4}
}
```

支持 TAG 模型／精度、NL 模型／引擎／量化／推理方式和并发建议。`update` 只合并传入字段，保留其余设置；模型与精度组合必须有效。`unset: ["concurrency"]` 取消单个字段要求；`action: "clear"` 清除本仓库全部要求，不能同时带 `config` 或 `unset`。未设置字段沿用分项预派或成员本机配置；已设置字段优先于工作区预派模板和分项预派，`config: {}` 不会绕过仓库要求。

新要求用于后续在线领取、预锁升级及新建离线工单。TAG／NL 分别核对模型字段；并发不同仅提示，远程调整仍须本机授权。运行中的分片及已导出的离线工单继续执行，不改写本机模型。新导出的分派清单包含仓库要求；未应用的旧清单若模型要求已变化，需要重新导出。不增删仓库，不修改成员归属。

`center_dispatch_state` 查询在线派单总状态；`center_dispatch_control` 的 `running` 控制启动／暂停。新版本首次上线默认暂停，管理员在网页顶部点击「启动派单」。暂停保留当前包和原预锁记录，阻止新包与预取包下发、预锁升级；已有离线工单可以继续，保存预派也不受影响。启动不取消某台设备的人工暂停。

设备离线时也可下发 `stop`，服务器保存停工意图，重连后执行；停止设备保留其租约，回收租约另行操作。释放前调用 `center_release_preview`，确认返回的租约列表和 `impact`；再用相同 `lease_ids`、`reason` 调用 `center_release`，带上 `confirmation`、实际 `confirmed_count` 和唯一 `request_id`。确认过期或租约变化需要重新预览，重试沿用原 `request_id`。释放保留已回传产物，并暂停原设备接单。

删除离线工单会撤销未完成占用，已回传结果与审计仍保留。成员完全离线时不会立即收到撤销，管理员应先通知他停止，避免继续做已重新分配的图片。
## 工作区派单方式

`center_workspace_dispatch(ws_id, mode)` 设置工作区分包方式：`auto` 自动分配待处理分项，`preassigned` 仅领取已指定给本用户或设备的分项。沿用模型要求、预派归属和任务范围；保留当前包、已预锁包及设备暂停。`center_dispatch_control` 仍控制全局启停；工作区 `allocation_mode` 控制仓库成员许可，与分包方式不同。

## 查询分片描述长度验收

调用只读工具 center_nl_token_quality，参数示例：

    {"repo":"MatchaCuratio/Anime-2024Dru768-8M","package":"shard-000155.tar"}

返回 caption_length 中的平均、最小和最大训练 token 数，低于 100 token 的图片数与占比，以及整片 5% 阈值、是否超标、待补数量和验收状态。超标表示中心已经将短描述单独退回补做；该查询不会触发重打。旧分片没有保存该验收快照时，caption_length 为 null。
