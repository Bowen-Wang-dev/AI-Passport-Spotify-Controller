# M1 Windows Companion — 本地验证 / Local validation

## 简体中文

### 范围与状态

只在 Windows PC 上读取 Spotify Desktop 信息、查询两行同步歌词、缩小封面，以及模拟 UP / OK / DOWN。不包含固件、设备端逻辑、WebSocket/HTTP 服务、音乐下载或音频播放代码。**所有音乐仍由 Windows Spotify Desktop 播放。** `--mock` 完全离线，不证明真实 Spotify 可用。

当前交付为 M1 本地验证工具的源码、测试与使用说明，不包含安装包或正式 Release。产品功能范围不变；UP 接受/观察与时限语义以 2026-11-08 更新的规格和协议草案为准；ROADMAP 区分“本地实现已提供”与“实机验收待完成”，Issue #1 仍保持开放。历史验证记录仅证明对应日期与范围的结果。

### 安装与固定依赖

Windows 10 1809+ / Windows 11、64 位 x64 Python 3.11+、Spotify Desktop。实际验证的 Python/Windows/Spotify 版本和结果见末尾记录。ARM64、32 位 Python 及所有其他 Python 版本的真实集成未验证。非 Windows 可安装并执行 Mock 测试，但不提供非 Windows Spotify 支持。

从项目根目录，在 PowerShell 运行（无需激活脚本）：

```powershell
Set-Location .\companion
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[test]'
.\.venv\Scripts\python.exe -m passport_companion --no-lyrics doctor
```

没有 Python 3.12 时可选择已安装的 3.11+，但需自行验证对应运行时。直接依赖固定为 `libspotifyctl==0.3.4`（Windows x64）、`Pillow==12.0.0`、测试依赖 `pytest==8.4.2`；HTTP 使用 Python 标准库，无需 Spotify OAuth 或 LRCLIB API key。发布的 Windows wheel 自带 DLL；DLL/系统运行库载入失败会明确失败，不静默改为全局媒体键。

### CLI

全局选项放在子命令**之前**。安装后也可使用 `.\.venv\Scripts\passport-companion.exe`。

```powershell
# 当前元数据、进度、封面转换状态、当前/下一句歌词
.\.venv\Scripts\python.exe -m passport_companion status
# 不请求歌词；diagnostics 不输出歌曲名或歌词正文
.\.venv\Scripts\python.exe -m passport_companion --no-lyrics --json doctor
# 实时监视；Ctrl+C 结束
.\.venv\Scripts\python.exe -m passport_companion watch
# Windows 真实终端交互：U=UP，O/空格=OK，D=DOWN，Q=退出
.\.venv\Scripts\python.exe -m passport_companion watch --interactive
# 同一进程内两次 UP；默认相隔 0.1 秒；立即报告接受情况
.\.venv\Scripts\python.exe -m passport_companion press up up
# 可选：按键分发结束后最多等待 3 秒，并额外输出后台观察结果
.\.venv\Scripts\python.exe -m passport_companion press up --observe
# 超时示例：两次尝试 Seek(0)，不发 Previous；接受不等于已观察完成
.\.venv\Scripts\python.exe -m passport_companion press up up --gap 2.1
# 离线演示，无外部请求和实际 Spotify 控制
.\.venv\Scripts\python.exe -m passport_companion --mock --json status
.\.venv\Scripts\python.exe -m passport_companion --mock press ok down
```

每次 `press` 默认立即输出一条结果，不等待后台 Seek 观察；Seek 的退出码 0 表示请求已接受，不证明已经回零。`press --observe` 在本组分发完成后最多等待 3 秒，额外输出当前后台观察结果；JSON 行含 `event:"seek_observation"` 及相同的控制结果字段。缺证据为 `ok:true, observed:false, reason:"confirmation_timeout"`，真正观察失败使 `--observe` 返回 1。`watch` 自动输出独立观察事件；人类可读状态区分 `ACCEPTED (observation pending)`、`ACCEPTED (unconfirmed)`、`OBSERVED` 与 `FAILED`。`status`/`doctor`/`press` 运行或控制失败退出码 1，非法参数为 2；`watch` 在断开时继续显示不可用。JSON 为一行一个对象；`watch --count 8 --interval 0.25` 提供有限轮询，播放快照只在变化时打印，控制/观察事件独立打印。

**两个独立 `press up` 进程不共享双击窗口。** 使用 `press up up` 或持续运行的交互 watch。逻辑按钮默认 40 ms 去抖；交互 CLI 使用 Windows Console 的真实按下/释放/repeat 记录，仅在新的按下沿生成动作，不能用按住 U 模拟双击。已提取的独立按下沿不再用 40 ms 二次过滤，避免排队的有效按压丢失。记录成批到达本身不能证明是合成输入，也不能据此丢弃有效独立按压。VT 终端必须保留真实 repeat/key-up 信息，否则不能保证正确解释物理按压。`ButtonInputQueue` 是独立组件，目前未接入 CLI；不能据此声称交互输入已通过该队列异步分发。输入模式退出时恢复；要求唯一控制台输入消费者，不支持时明确报错，不回退到无法区分长按的 `getwch`。

首次有效 UP 发送 Seek(0)，适配器返回原生接受时即返回成功的 accepted/pending，并以此刻开始严格的 **0–2.000 秒（含边界）**同曲窗口；不等观察完成，也不增加分发宽限。identity、generation 和截止时间在实际 Previous 原生分发门禁再次校验。观察异步进行，缺少新证据为 accepted-unconfirmed，不伪造 observed，也不撤销窗口；明确切歌、连接变化、请求拒绝或观察到错误状态才撤销。超时后的 UP 重新 Seek(0)，没有隐式 Previous 回退。暂停 Seek 不调用 Play；若观察到上游意外恢复，会尝试重新 Pause 并报告失败。

### 模块与失败语义

- `models.py`：不可变歌曲、快照、能力、控制结果，以及可替换 `SpotifyAdapter` Protocol。
- `spotify.py`：仅使用已核查的 libspotifyctl 0.3.4 API：`SpotifyClient.start/close/latest_state`、`position_smooth_ms`、`play/pause/next/previous/seek_ms` 及生命周期/切歌回调。读取标题/歌手/专辑、毫秒位置/时长、`album_art` 字节和能力。
- `buttons.py`：独立业务状态机，monotonic 时钟可注入；没有网络逻辑和隐藏 Previous 回退。
- `lyrics.py`：LRCLIB `/api/get` 严格匹配标题/歌手/专辑/时长，解析 LRC，按最新位置选择两行；有界内存缓存、请求超时、限速与错误回退。缺失、超时、错配不是同步歌词。歌词网络查询位于独立单线程 worker，不阻塞按键路径；旧歌曲结果会被丢弃。
- `artwork.py`：PC 上处理为 160×160（可设 128×128）JPEG；缺失、损坏和超限返回明确回退。压缩输入 ≤4 MiB、解码 ≤16M 像素、JPEG 输出 ≤64 KiB；处理 EXIF 方向、透明度和 RGB 转换，不在磁盘缓存。
- 歌词边界：响应默认 ≤1 MiB（配置最大 4 MiB），元数据每字段 ≤512 字符；LRC ≤262,144 字符、每行 ≤4,096 字符、≤8,192 行及 ≤10,000 时间事件。LRU 默认 64 条（最大 256）；正结果/无歌词/失败缓存默认 3,600/120/5 秒。429 完整遵守数值或 HTTP-date `Retry-After` 并增加 jitter；不可表示的有效超长值保守禁用本进程请求，不提前重试。
- `service.py` / `cli.py` / `console_input.py`：本地编排、验证与 Windows Console 事件读取。元数据/原始时间线双重采样，generation 在发布前复核，最多重读三次；连续变化则报告 `snapshot_unstable`，不拼接旧标题和新进度。仅首次从原生平滑位置启动，之后按一致的原始时间线样本与 monotonic 时钟插值；新样本、暂停/切歌重建基准。歌词始终使用这一个播放快照的位置，不维护另一套歌词时钟。
- `mock.py`：确定性内存播放器；测试素材是原创虚构文本及内存生成图片。

**重要上游事实：** 0.3.4 原生 SMTC `Play/Pause/Next/Previous/Seek` 只分发异步请求，没有等待 Windows 异步布尔结果；不能把原生 `true` 当成完成。`ControlResult.accepted` 表示请求已接受；`observed` / Python `confirmed` 才表示新状态证据确认。Seek 接受即 `ok=True, accepted=True, pending=True, observed=False`；异步观察结束仍缺证据则为 accepted-unconfirmed（`ok=True, pending=False, observed=False`，由 `reason` 说明，例如 `confirmation_timeout`），不撤销窗口。拒绝为 `accepted=False`；已接受后观察到错误状态仍可报告失败。其他 transport 动作仍需观察成功，不能把任意动作的 `ok` 都解读为原生接受。

Seek 只有在同一 identity 出现**不同于旧原始时间线、等于请求目标的新样本**，且从样本观察时刻起的进度演进一致时才标为 observed；不能从命令提交时刻外推来制造证据。默认 2 秒观察预算与 UP 窗口是独立概念，观察不得阻塞第二次 UP 或延长其原生分发截止时间。100 ms 采样/插值一致性检查只适用于新样本；旧 0/100/400 ms、原始时间线已为目标（含旧 raw=0 而平滑进度较大）、未收到精确目标新样本都不能证明完成，应诚实保留 accepted-unconfirmed。真实控制验证需先移到明确非零位置再验证回零；本轮未执行任何真实控制。

命令、I/O、状态门禁遵循固定锁顺序；只有已核实为分发式的短 native transport 调用位于门禁内，native 读取、确认等待和 close/join 不持状态门禁。已处理的 TrackChanged/Closed 与分发线性化，不会夹在前置条件检查和调用之间；**无法原子阻止尚未被 Windows 通知的外部切歌**，因为上游没有带曲目 ID 的条件控制接口。

### 测试

```powershell
# 默认运行：所有离线测试；真实集成自动 skip
.\.venv\Scripts\python.exe -m pytest -q
# 明确只跑 Mock/离线单元测试
.\.venv\Scripts\python.exe -m pytest -m 'not integration' -q
# 真实只读集成：先打开 Spotify 并选择普通歌曲（有封面）
$env:PASSPORT_RUN_INTEGRATION = '1'
.\.venv\Scripts\python.exe -m pytest tests\test_windows_integration.py -m 'integration and not controls' -q
# 有副作用：真实 Play/Pause/Next/Previous/Seek 与 UP；请勿和手动操作并行
$env:PASSPORT_RUN_CONTROLS = '1'
.\.venv\Scripts\python.exe -m pytest tests\test_windows_integration.py -q
Remove-Item Env:PASSPORT_RUN_INTEGRATION, Env:PASSPORT_RUN_CONTROLS
```

真实控制测试会短暂切歌/播放，**仅在用户明确同意后运行**；恢复上下文将原位置与播放/暂停状态分为独立清理步骤。即使一个失败或抛异常，仍尝试另一个；已有主异常通过 `add_note` 附加清理错误，不被覆盖，无主异常时聚合报告清理失败。只在仍为原曲时恢复进度，已在原位置则不做无意义 Seek；不盲目导航未知队列。随机/重复/相邻同名曲或手动操作仍可能使原曲无法恢复，此时明确报告。真实不可用不能以 Mock 替代通过。

### 已知限制与后续验收

- 无固件、服务端口、设备 UI 或端到端设备验收；本实现不构成 v0.1 产品发布。
- libspotifyctl 不暴露独立的 `can_play/can_pause`，对应候选能力由当前状态推断，必须以实际调用/观察结果为准；广告禁用控制，不偷偷尝试替代命令。
- 上游没有稳定 Spotify 曲目 URI/实例 ID；版本号、连接代次和元数据用于失效处理。相邻完全相同元数据的不同曲目可能无法区分，Next/Previous 可能诚实地报告确认超时。时间线和元数据由不同上游事件更新，已加入短稳定窗口降低过渡态误判，但不能提供平台原子性保证。
- 无曲目或未知时长时不假同步歌词；多歌手标注、remaster/live 版本等严格不匹配会回退。LRCLIB 仅在运行时访问；不承诺每首歌曲都有歌词，不记录/再分发整首歌词或封面。
- 网络设置 socket 超时并在读取间检查预算，但不能保证 DNS 查询/持续缓慢响应的严格总墙钟截止时间。`status` 的歌词等待上限不等于整个进程的退出上限；关闭时已经运行的 worker 仍可能等待网络结束。按键不会因此阻塞，但歌词和退出可能延后。
- 暂未在真实广告、Spotify 完全退出/重启、Windows 睡眠唤醒或长期运行中完整验收；广告/连接重置/不可用等边界有 Mock 测试，睡眠和长期稳定性尚待验证，不能宣称对应实机测试通过。
- 真实 Spotify 行为依赖本机版本、SMTC 会话和队列。目标最低 Windows/Python 版本尚待矩阵验证。后续先独立审查本地结果，再决定是否更新 M1 ROADMAP；不自动推进 M2/M3。

## English

### Scope and installation

M1 is a **local-only Windows validation tool**: Spotify metadata/transport, two synced lyric lines, small JPEG artwork, and simulated UP/OK/DOWN. There is no firmware, network server, device implementation, music download, or audio playback path. **All music continues to play in Windows Spotify Desktop.** Mock mode is offline and does not validate real Spotify.

Use x64 Python 3.11+ on Windows 10 1809+ / Windows 11 and run the PowerShell installation commands above from the project root. Tested versions are recorded below; other Python versions, ARM64 and minimum Windows versions are not certified. Pinned direct dependencies are **libspotifyctl 0.3.4**, **Pillow 12.0.0**, and **pytest 8.4.2**. HTTP uses the standard library. No OAuth or LRCLIB key is needed; load failures are explicit. This delivery contains M1 local-validation source, tests and instructions, not an installer or formal Release. Product scope remains unchanged; the specification and protocol draft now reflect the 2026-11-08 UP acceptance, observation and timing rule. ROADMAP distinguishes available local implementation from pending real-world qualification; Issue #1 remains open. Historical records establish only the results observed on their stated dates and within their stated scope.

### Commands and semantics

The shared PowerShell examples above are runnable commands. Global options precede the subcommand. `status` displays metadata, position, art-processing status and the current/next lyric lines. `doctor` reports runtime/dependency versions and availability without track names or lyric bodies. `watch` polls live changes; `watch --interactive` uses a real Windows console with **U=UP, O/space=OK, D=DOWN, Q=quit**. `press up up` shares one state machine; separate CLI processes do not share an UP window. `--json` emits JSON lines and `--mock` performs no network/player I/O. Default `press` emits one immediate result per press: an accepted Seek returning exit 0 is not proof of observed completion. Optional `press up --observe` waits up to three seconds after dispatching the group and emits extra current background results with `event:"seek_observation"` and the same control-result fields. Missing evidence is `ok:true, observed:false, reason:"confirmation_timeout"`; a genuine observed failure makes `--observe` exit 1. Watch emits observation events automatically, independently of changed playback snapshots. Human output distinguishes `ACCEPTED (observation pending)`, `ACCEPTED (unconfirmed)`, `OBSERVED` and `FAILED`. Failure exit codes are 1 (runtime/control) and 2 (arguments); watch keeps running through disconnects.

Logical buttons default to a 40 ms debounce. Interactive input uses physical Windows Console down/up/repeat records and emits only new down edges: holding U and its repeat must not generate a double-press. Distinct queued edges bypass redundant time debounce. Batch arrival alone cannot prove synthetic input or justify dropping valid presses. VT terminals must preserve genuine repeat/key-up information; otherwise correct physical press interpretation cannot be guaranteed. `ButtonInputQueue` remains a standalone component and is not integrated into the CLI. Console modes are restored on exit; a sole console-input consumer is assumed, and unsupported input fails explicitly without getwch fallback.

First UP dispatches Seek(0). The adapter returning native acceptance immediately succeeds as accepted/pending and starts a strict **0–2.000-second inclusive** monotonic same-track window. Observation neither delays its start nor adds dispatch grace. The armed identity, generation and deadline are checked at the actual native Previous gate. Missing fresh evidence remains accepted-unconfirmed and does not disarm; explicit track/connection changes, rejection or observed wrong state disarm. After timeout, UP starts a fresh Seek(0), with no implicit Previous fallback. Paused seeking does not call Play; observed unexpected resume triggers best-effort Pause restoration and explicit failure.

The modules isolate data contracts, native integration, buttons, lyrics, artwork, orchestration, CLI and console event input. Native `true` means dispatch, not completion: upstream 0.3.4 does not await the Windows asynchronous boolean. `ControlResult.accepted` means accepted; `observed`/Python `confirmed` means fresh evidence proved the effect. An accepted Seek returns `ok=True, accepted=True, pending=True, observed=False`. When asynchronous observation finishes without evidence it remains successful accepted-unconfirmed (`ok=True, pending=False, observed=False`, with a `reason` such as `confirmation_timeout`), preserving the window. Rejection has `accepted=False`; an observed wrong state can still fail an accepted request. Other transport actions still require observed success: `ok` is not a universal synonym for native acceptance.

Only a changed raw timeline sample exactly at the requested target on the same identity, with consistent evolution anchored at its observation, can prove Seek observed. The default two-second observation budget is separate from the UP deadline; it must not block the second UP or extend its dispatch window. Apply the 100 ms sampling/interpolation consistency check only after fresh evidence, never as an old-position success tolerance. Stale near-zero samples, an already-at-target raw timeline, or absence of a fresh exact target sample remain accepted-unconfirmed, even if a real effect may have occurred. Real validation must first move clearly away from zero and requires explicit authorization; no actual controls are performed in this repair run.

Snapshots bracket native reads with generation checks and double-sample metadata/raw timeline, retry at most three times, and return `snapshot_unstable` rather than mixed data. Native smooth position bootstraps only the first sample; consistent raw samples and a monotonic anchor drive later interpolation and the single lyric-selection position. Lock order is command → I/O → state. Only verified short asynchronous native dispatch occurs under the state gate; reads, confirmation waits and close/join do not. Processed callbacks are linearized with dispatch, but Windows changes not yet notified cannot be made atomic without an upstream conditional-track control API.

Lyrics use strict normalized title/artist/album/duration matching against LRCLIB `/api/get`, a bounded in-memory cache, sequential identified requests and explicit no-match/network/rate-limit fallbacks. A single background worker keeps network I/O off the control path and discards obsolete-track results. Artwork is processed only on the PC to 160×160 or 128×128 JPEG: compressed input is limited to 4 MiB, decoded images to 16M pixels and output JPEGs to 64 KiB. Lyric responses default to 1 MiB (maximum configurable 4 MiB); each metadata field is limited to 512 characters. LRC limits are 262,144 characters, 4,096 per line, 8,192 lines and 10,000 events. The LRU defaults to 64 entries (maximum 256), with default positive/no-lyrics/failure TTLs of 3,600/120/5 seconds. Numeric and HTTP-date Retry-After delays are fully respected with jitter; unrepresentably large valid delays conservatively disable requests for the process. No real lyrics or cover files are included in the repository.

### Tests and limitations

Use the shared pytest commands above. Default tests skip real integration; `-m 'not integration'` explicitly runs offline tests. Actual Windows tests require `PASSPORT_RUN_INTEGRATION=1`; mutating transport tests additionally require `PASSPORT_RUN_CONTROLS=1`. Open Spotify on an ordinary track with cover art and avoid concurrent manual controls. Tests exercise real seeks from nonzero positions, paused seeking, UP timeout/double-press and transport actions. Mutating tests require explicit user consent. Their restoration context independently attempts original position (only on the original track) and status, even when one step fails. Cleanup errors are attached as exception notes without masking the primary error, or aggregated if there is no primary error. An already-original position needs no Seek. Unknown queues are never blindly navigated; queue modes, identical-metadata tracks and concurrent changes can prevent full restoration and are reported. Mock results never stand in for a real pass.

No device or end-to-end v0.1 validation is claimed. Play/pause capability is inferred because upstream does not expose independent capability flags. Stable track IDs are unavailable; identical metadata can make skips unverifiable. Metadata and timeline updates are not atomic; brief stability checks reduce but cannot eliminate transient observations. Strict lyric matching may reject multi-artist/version variants and unknown duration; missing lyrics remain an explicit fallback. Socket timeouts and between-read budget checks do not enforce a hard total deadline for DNS or trickle responses. The lyric wait limit in `status` is not a process-exit limit: an already-running worker may delay shutdown until its request ends, without blocking button controls. Actual ads, full Spotify exit/restart, sleep/resume, long-duration operation and the minimum platform matrix still require testing; only the relevant ad/connection/unavailable boundaries have Mock coverage, not sleep or soak qualification. Review local evidence before changing the M1 roadmap; M2/M3 are not implemented.

## 实测记录 / Verification record

### 2026-11-08 — 当前修复与证据边界 / Current repair and evidence boundary

当前规则已改为原生接受即成功并启动严格含边界的两秒 UP 窗口，观察异步；缺证据保留 accepted-unconfirmed，不撤销窗口。**修复前**离线基线为 **44 failed, 290 passed, 2 deselected**，不是最终结果。本轮实际复测如下；下方其他日期的历史结果仍仅证明其各自范围。

- **最终离线测试：386 passed, 2 skipped，0.93 秒。** 在 `PASSPORT_RUN_INTEGRATION=0`、`PASSPORT_RUN_CONTROLS=0` 下运行 `python -m pytest -q --tb=short`；两项真实集成 skip 不计为通过。
- **并发压力回归：** 20 次独立 pytest 运行，每次覆盖 callback gate、callback-vs-button thread、observation cancellation/close、full-queue bounded close 四项，合计 **80 passed**；主测试结果仍为 386 passed / 2 skipped，不与压力重复次数混算。
- **环境/语法/源码检查：** `pip check` 与 `compileall src tests` 均通过；修改的 Python 文件编辑器诊断无错误，源码卫生与 `git diff --check` 通过，未发现凭据模式文件。生成的 wheel/build 与临时验证文件均已清理。
- **构建与隔离安装冒烟：** 使用 `pip wheel --no-deps --no-index --no-build-isolation` 本地构建 wheel，安装到独立 `--target` 目录，以 `Python -I` 验证从该目录导入；Mock `press up --observe` 先输出 accepted/pending，随后单独输出 observed 事件，退出码 0。没有保留或发布构建产物。
- **构建环境恢复：** 首次构建因缺少已声明的 `setuptools.build_meta` 后端失败；恢复已有 `setuptools>=68` 要求（虚拟环境安装 84.2.1）后通过，没有修改依赖清单或运行时依赖。
- **交付/验收边界：** 仅源码、测试与文档，不创建 GitHub Release、tag 或安装包；源码提交/推送尚不在此宣称完成。本轮无真实 Spotify 控制、网络/固件验证；Mock 不是实机证据，M1 未完整验收，Issue #1 保持开放。

The current rule succeeds and starts the strict inclusive two-second UP window at native acceptance; observation is asynchronous and missing evidence remains accepted-unconfirmed without disarming. The **pre-repair** offline baseline was **44 failed, 290 passed, 2 deselected**, not the final result. On 2026-11-08, `python -m pytest -q --tb=short` with both real-integration/control flags set to `0` produced **386 passed, 2 skipped in 0.93 s**; the skips are not passes. Separately, 20 fresh pytest runs of four concurrency cases (callback gate, callback-versus-button thread, observation cancellation/close and full-queue bounded close) yielded **80 passes**; these repeated stress cases do not change the main-suite total. `pip check`, `compileall src tests`, modified-Python editor diagnostics, source hygiene and `git diff --check` passed; no credential-pattern files were found. Generated wheel/build and temporary verification files were cleaned. A local wheel built with `pip wheel --no-deps --no-index --no-build-isolation` was installed into an isolated `--target`; `Python -I` verified imports from that target, and Mock `press up --observe` returned accepted/pending followed by a separate observed event, exit 0. The initially missing declared build backend was restored using the existing `setuptools>=68` requirement (84.2.1 in the venv), without manifest/runtime-dependency changes. No build artifacts were retained or published. Delivery remains source/tests/documentation only; no commit/push completion, GitHub Release, tag, installer, actual Spotify controls, network/firmware validation or live qualification is claimed. M1 remains unqualified and Issue #1 stays open.

### 2026-11-06 — R1–R6 修复（历史规则） / Fix regression run (historical semantics)

> **历史规则说明 / Historical rule note:** 下列通过记录对应当时“观察确认后才激活，未确认即撤销”的旧规则；该规则已由 2026-11-08 的接受即激活、异步观察规则替代，不是当前规格。 / These results used the former confirmed-only arming/unconfirmed-disarms rule, superseded on 2026-11-08 by acceptance-based arming and asynchronous observation; they are not the current specification.

- **先红后绿 / Red before green：** R1–R3 初始 24 项失败；R5/R6 七项失败；R4 先复现长按/排队按下错误，再实现新的输入模块。补充了连续时间线推进和浮点截止时间回归，未删除、skip 或降低原有测试要求。
- **完整结果 / Full suite：334 passed, 0 failed, 2 skipped**（默认真实集成未选）。原有 246 项全部保留；新增 88 项（27 核心、6 清理、55 Console），原 User-Agent 测试改为精确项目 URL 检查。原有两个 Seek 故障注入包装器仅补充身份参数转发，Fake Clock 与 Mock 共用时间基准。
- **独立 Mock / Focused regressions：88 passed**；两个线程交错回归各额外执行 50 次，**100 次均通过**，未出现 deadlock。覆盖旧近零进度、0/300/700/1500 ms 延迟、playing/paused、采样后进度更新、第二次 UP 前切歌/超时、读取中断线/切歌、长按 repeat、排队独立按下、清理失败与原异常保留。
- **真实只读 / Actual read-only：1 passed, 1 controls deselected**；Windows 11 10.0.26300 / Python 3.12.10，doctor 已观察连接、元数据字段、进度/总时长与 JPEG 转换。没有真实 Play/Pause/Next/Previous/Seek/UP 调用；未做实际键盘长按测试或真实同步歌词成功匹配。
- **其他检查 / Other checks：** `compileall`、`pip check`、Mock CLI status/press 与真实 doctor 通过；确认预算使用绝对 monotonic deadline，避免浮点剩余时间无法推进造成 spin。Python 3.11 语法解析不是该运行时集成认证。
- **修复摘要 / Fixes：** R1 新时间线证据与 accepted/confirmed 分离；R2 identity/deadline 下沉至 native dispatch gate；R3 generation 双采样发布；R4 Console down/up/repeat；R5 独立 best-effort restore / primary exception notes；R6 正确项目 User-Agent。
- **边界 / Qualification：** 已交付可独立复核的修复代码，**不据此宣告 M1 实机控制验收完全通过**。已在目标附近但无法证明新时间线的 Seek 会保守未确认；Windows 尚未通知的外部切歌不可原子阻止；网络硬总截止、最低平台矩阵、广告/重启/睡眠/长期运行仍待验证。没有新增依赖、固件、音频、WebSocket、提交或推送，ROADMAP 未更改。

**English verification summary:** The 2026-11-06 fix run preserves all 246 prior offline tests and adds 88 regressions: **334 passed, 0 failed, 2 opt-in integration skips**. The focused new regressions pass independently; two threaded callback/input cases also pass 50 repetitions each. Regression tests were written and observed failing before fixes. Compile/dependency checks, Mock CLI and actual Windows read-only metadata/art tests pass (**1 passed, 1 mutating test deselected**). No actual playback controls, physical keyboard-repeat test, or successful live synced-lyrics match was performed. Existing test wrappers only forward the new identity preconditions; the User-Agent assertion is stricter, not weakened. R1–R6 are implemented for independent review, but this is **not full M1 real-control qualification**. Raw-at-target/no-fresh-sample Seek remains explicitly unconfirmed; unnotified external changes, hard total network deadlines and platform/ad/restart/soak validation remain limitations. No dependencies, device features, audio, WebSocket service, commits or pushes are added.

### 2026-11-05 — 修复前历史 / Pre-fix historical observations

- Windows: Microsoft Windows 11 Pro, build **10.0.26300**, x64; Python **3.12.10**.
- Spotify Desktop product version: **1.3.6.1921**; dependencies: **libspotifyctl 0.3.4**, **Pillow 12.0.0**, **pytest 8.4.2**.
- 最终默认测试 / Final default suite: **246 passed, 2 skipped** (0.81 s). 两项 skip 是未选择真实运行时的集成测试，不计作通过 / The skips are opt-in real integration tests, not passes.
- 显式真实 Windows 集成 / Explicit actual Windows suite: **2 passed** (8.04 s), with both integration/control environment flags enabled. Metadata/title/artist/album, status, position/duration, cover bytes and 160×160 JPEG, Play/Pause/Next/Previous, UP timeout/double-press, nonzero-to-zero Seek in **playing and paused** states were observed; paused Seek stayed paused.
- 真实 CLI / Actual CLI: `doctor` reported all required metadata flags and successful JPEG conversion; installed entry-point `watch` showed advancing positions **7014 → 7131 → 7239 ms** while playing. These are real Windows observations, not Mock output.
- 真实 LRCLIB 请求 / Live LRCLIB lookup: current-track result **`none`**, with empty current/next fallback and working control/art paths. **A successful real synced-lyrics match was not demonstrated.** LRC parsing, positioning, mismatch/no-lyrics/network failures and rate-limit handling passed offline tests using original fictional text.
- 初次真实控制测试暴露过渡态误判；已修复为稳定元数据确认，添加回归测试后真实控制通过 / The initial real control test exposed transient-metadata confirmation; fixed with stable observations, new regression tests and a passing real rerun.
- `pip check`: **No broken requirements found**; `compileall`: passed; editor Problems: **No errors found**. All **17** Python files also parsed with Python 3.11 grammar; **this is not a Python 3.11 runtime/integration test**.
- 本地 Git 三项命令均明确返回 `not a git repository`；远端最近提交只作上下文参考：`02732f628081bdfeb4d93efb4f2758ee8409b9ed`（2026-11-05，documentation bootstrap），不能据此声称本地分支或基线一致 / Local Git commands returned `not a git repository`; the remote commit is context only, not proof of the local branch/baseline.
- 保持 M1 关卡待验收，不更改 ROADMAP。后续需要真实可匹配的同步歌词示例、退出/重启/广告与长期稳定性验证及独立代码审查 / M1 remains unqualified in ROADMAP pending a real synced match, restart/ad/soak checks and independent review.

## 上游 API 核查 / Upstream API verification

- [Issue #1: M1 scope and acceptance](https://github.com/Bowen-Wang-dev/AI-Passport-Spotify-Controller/issues/1)
- [libspotifyctl 0.3.4 Python source and public signatures](https://github.com/ColdMeekly/spotifyctl/blob/v0.3.4/bindings/python/libspotifyctl/__init__.py)
- [libspotifyctl 0.3.4 SMTC asynchronous dispatch implementation](https://github.com/ColdMeekly/spotifyctl/blob/v0.3.4/src/smtc_source.cpp)
- [libspotifyctl 0.3.4 transport selection](https://github.com/ColdMeekly/spotifyctl/blob/v0.3.4/src/client_win32.cpp)
- [Microsoft SMTC TryChangePlaybackPositionAsync and asynchronous result](https://learn.microsoft.com/en-us/uwp/api/windows.media.control.globalsystemmediatransportcontrolssession.trychangeplaybackpositionasync)
- [Windows Console KEY_EVENT_RECORD down/up and repeat semantics](https://learn.microsoft.com/en-us/windows/console/key-event-record-str)
- [LRCLIB official API documentation](https://lrclib.net/docs)
- [LRCLIB metadata query implementation](https://github.com/tranxuanthang/lrclib/blob/main/server/src/routes/get_lyrics_by_metadata.rs)

核查上游接口并独立编写适配逻辑，没有复制或捆绑第三方项目源码。已安装包元数据显示 libspotifyctl 使用 MIT、Pillow 12.0.0 使用 MIT-CMU、pytest 使用 MIT；再分发依赖前仍须核对上游 LICENSE 和分发包的许可证文件。本仓库自身许可证仍未选定，不能据此推定授权。歌词和封面权利属于相应权利人，运行时处理不意味着允许再分发。

The adapter is independently implemented against verified APIs; no upstream source is vendored. Installed metadata identifies libspotifyctl and pytest as MIT and Pillow 12.0.0 as MIT-CMU; upstream LICENSE files and distribution notices still need review before redistribution. This does not choose a license for this repository. Runtime lyric/art handling does not grant redistribution rights.
