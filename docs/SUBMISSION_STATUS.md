# 阶段提交说明 / Interim Submission Report

**提交整理日期：2026-11-08**

**当前交付边界：** 修复本地未完成草稿，仅交付源码、测试和文档；用户要求 source commit/push，不创建 GitHub Release、tag 或安装包。本说明不宣称提交/推送已完成，最终以 Git 记录为准。不执行真实 Spotify 控制，不新增网络服务或固件；M1 未完整验收，Issue #1 保持开放。

**项目：AI Passport Spotify Controller**

**提交定位：未完成项目的阶段成果，不是完整 MVP 或正式产品发布。**

## 1. 当前做到什么程度

目标是让 FOLOTOY AI Passport 显示 Windows Spotify 的正在播放信息，并提供 UP / OK / DOWN 三键控制。音乐始终由 Windows Spotify Desktop 播放，设备不接收或播放音频。

目前交付的是 **Windows 端本地 Companion 原型、命令行验证工具、自动化测试和设计文档**。尚未实现设备固件、设备界面和局域网服务，因此不能在 AI Passport 真机上完成端到端使用。

| 阶段 | 实际状态 | 是否完成验收 |
| --- | --- | --- |
| M0：需求、架构、协议、开发文档 | 已有中英双语文档；协议是设计草案 | 文档初始化已完成，不等于功能完成 |
| M1：Windows 本地 Companion | 2026-11-08 接受/异步观察规则修复；离线 386 passed / 2 skipped，环境/编译与隔离安装冒烟通过；历史实机记录单列 | **进行中，未完整验收；#1 开放** |
| M2：设备固件、静态 UI、按键 | 未实现 | 未验收 |
| M3：Wi-Fi 服务、协议和设备联调 | 未实现 | 未验收 |
| M4：长期稳定性、打包和发布 | 未完成；只有本地测试与安装步骤 | 未验收 |

不使用“完成 50%”之类未经量化的比例，也不把离线测试通过等同于产品完成。

## 2. 已完成的实现

| 项目 | 已交付内容 | 代码依据与边界 |
| --- | --- | --- |
| 数据模型 | 歌曲、播放快照、能力、控制结果与可替换适配器接口 | [models.py](../companion/src/passport_companion/models.py) |
| Windows Spotify 适配器 | 读取曲目信息、播放状态、位置、时长和封面；提供播放、暂停、切歌及 Seek | [spotify.py](../companion/src/passport_companion/spotify.py)；依赖本机 Spotify/SMTC，不能保证所有环境可用 |
| 三键业务逻辑 | OK 切换播放/暂停；DOWN 下一首；首次 UP 分发 Seek(0)，原生接受即启动严格含边界的两秒窗口，后台异步观察；同曲第二次有效 UP 经原生门禁请求 Previous | [buttons.py](../companion/src/passport_companion/buttons.py)；PC CLI/Windows Console 输入，不是设备实体按键驱动 |
| 同步歌词处理 | LRCLIB 严格元数据匹配、LRC 解析、当前/下一句选择、缓存、限速及无歌词回退 | [lyrics.py](../companion/src/passport_companion/lyrics.py)；**尚无真实同步歌词成功匹配的演示证据** |
| 封面处理 | 在 PC 上转换为小尺寸 JPEG，处理缺失、损坏及大小超限 | [artwork.py](../companion/src/passport_companion/artwork.py)；不包含设备解码/渲染 |
| 本地编排与 CLI | status、doctor、watch、press、JSON 输出及离线 Mock；歌词查询不占用按键控制路径 | [service.py](../companion/src/passport_companion/service.py)、[cli.py](../companion/src/passport_companion/cli.py)、[mock.py](../companion/src/passport_companion/mock.py) |
| 测试与说明 | 离线/可选集成测试、固定直接依赖、安装与复现步骤、已知限制 | [tests](../companion/tests/)、[pyproject.toml](../companion/pyproject.toml)、[Companion README](../companion/README.md) |

## 3. 未完成与尚未验证

### 尚未实现

- ESP-IDF / LVGL 固件、BSP/引脚确认、屏幕渲染、中文字体、实体按键及刷机/恢复流程。
- WebSocket / HTTP 服务、设备通信、令牌校验、封面传输、断线重连和全量状态恢复。
- Windows 安装包、固件构建产物、CI 和可复现的完整产品发布流程。
- AI Passport 真机上的显示、控制、歌词与封面端到端验收。

### 已有代码但证据不足

- 真实 LRCLIB 同步歌词匹配：历史请求返回 `none`；离线 LRC 测试不证明真实歌曲匹配成功。
- 真实广告、Spotify 完全退出/重启、Windows 睡眠唤醒及长时间运行未完整验收。
- 最低 Windows/Python 版本、ARM64 和其他运行时没有完整验证矩阵。
- 上游缺少稳定曲目 ID，相邻曲目元数据完全相同时可能无法确认切歌；超时明确报告失败，不伪造成功。
- 网络超时不能保证 DNS 或持续缓慢响应的严格总时限；已运行的歌词请求可能延迟进程退出。
- 仓库许可证尚未选定；第三方依赖及歌词/封面的再分发许可仍需单独核对。公开仓库不等于已授予开源许可。

### 原本就不在范围内

设备端音频播放、音乐下载、蓝牙音箱、麦克风/语音助手、音量控制、触屏、播放列表操作及设备端 Spotify 登录不是“漏做”的功能，而是产品规格明确排除的内容。

## 4. 哪些改了

### 当前 Git 状态与 2026-11-08 行为修复

工作目录是 Git 仓库，HEAD 已与 `origin/main` 的 `2580188` 对齐，本地源码修改保留；旧记录中的“无 Git 工作区”不是当前状态。交付为源码 commit/push，不代表产品发布或里程碑验收；实际提交与推送结果以最终 Git 记录为准。

首次 UP 分发 Seek(0)，适配器返回原生接受即 `ok:true, accepted:true, pending:true, observed:false`，从该时刻启动严格 **0–2.000 秒（含边界）**同曲窗口，不等观察、不增加分发宽限。观察异步进行：缺证据保留成功的 accepted-unconfirmed（`observed:false`，`reason` 说明），不撤销窗口；明确切歌、连接变化、拒绝或观察到错误状态会撤销。第二次有效同曲 UP 必须经过原生 identity/generation/截止时间门禁；超时重新 Seek(0)，没有隐式 Previous 回退。

CLI 默认每次按压输出即时结果；Seek 退出码 0 表示接受而非观察完成。可选 `press up --observe` 在分发结束后最多等待 3 秒并输出 `event:"seek_observation"`；`watch` 自动输出独立观察通知。Windows Console 读取真实 down/up/repeat，不因批量到达丢弃有效独立按压；VT 终端须保留真实 key-up/repeat。`ButtonInputQueue` 仍是独立组件，未接入 CLI。Mock 不是实际播放器或物理输入证据。

### 2026-11-07 历史提交整理：相对原 GitHub 文档基线

以下仅保留当日整理范围，不是当前 HEAD 或本次修复清单。对照远端原提交 `02732f628081bdfeb4d93efb4f2758ee8409b9ed`（`docs: add bilingual development.md plan`）：

- 新增 `companion/` 本地实现、测试、依赖配置和使用说明；这些代码在本次整理前已存在于本地，并非本轮重新开发。
- README 与开发说明由“只有规划文档”更新为“已有 M1 本地原型”，同时保留未完成 MVP 的说明。
- 本轮新增本报告和根目录忽略规则，避免将虚拟环境、缓存、生成元数据、凭据和下载内容作为交付文件。
- 本轮把路线图 M1 的过期“未开始”改为“进行中、未完整验收”，**没有将验收关卡标成通过**。
- 本轮修正 Companion 说明中“本地没有 Git、尚未连接仓库”的过期描述；2026-11-05 的历史记录保留并明确属于历史证据。
- 产品范围、架构和协议草案没有扩展；本轮不新增产品功能，不关闭未完成的里程碑或发布正式版本。

### 历史实现中的修正

原有 2026-11-05 记录记载：初次真实控制测试发现元数据过渡态误判，后改为稳定观察确认并加入回归。随后“观察确认才激活、未确认即撤销/失败”的旧 Seek 语义已被 2026-11-08 的原生接受即激活规则替代。历史测试结果不证明当前修复通过，也不冒充本轮重新实测成果。

## 5. 验证结果与时间范围

### 2026-11-08 当前修复

**修复前**离线基线为 **44 failed, 290 passed, 2 deselected**，不是最终结果。2026-11-08 完成当前修复复测：

| 验证项 | 本轮实际结果 | 证据边界 |
| --- | --- | --- |
| `python -m pytest -q --tb=short` | **386 passed, 2 skipped，0.93 秒** | `PASSPORT_RUN_INTEGRATION=0`、`PASSPORT_RUN_CONTROLS=0`；两项真实集成 skip 不计为通过 |
| 并发压力回归 | 20 次独立 pytest 运行 × 4 项，合计 **80 passed** | callback gate、callback-vs-button thread、observation cancellation/close、full-queue bounded close；单列重复压力次数，不改变主测试 386/2 总数 |
| `pip check`；`compileall src tests` | 均通过 | 当前依赖声明一致性与源码/测试语法检查，不是实机认证 |
| 编辑器诊断与源码卫生 | 修改的 Python 文件诊断无错误；源码卫生、`git diff --check` 通过，未发现凭据模式文件 | 生成的 wheel/build 和临时验证文件均已清理；不据此宣称实机或产品认证 |
| `pip wheel --no-deps --no-index --no-build-isolation` 与隔离安装 | wheel 本地构建成功，安装至独立 `--target`；`Python -I` 断言从该目录导入成功 | 仅构建/安装冒烟；产物未保留或发布，不是安装包或 Release |
| 隔离安装后的 Mock `press up --observe` | 先输出 accepted/pending，随后单独输出 observed 事件；退出码 0 | 证明离线 CLI/观察输出路径，不证明真实 Spotify 或物理输入 |

首次构建因环境缺少已声明的 `setuptools.build_meta` 后端失败；按已有 `setuptools>=68` 声明恢复（虚拟环境安装 84.2.1）后通过，没有更改依赖清单或运行时依赖。本轮没有真实 Spotify 控制、网络/固件验证，没有推进 M1 验收或关闭 #1；源码提交/推送尚不在此宣称完成。

### 2026-11-07 历史验证（不是当前修复复测）

测试环境为 Windows x64、Python **3.12.10**；项目直接依赖为 libspotifyctl **0.3.4**、Pillow **12.0.0**、pytest **8.4.2**。

初次测试因当前虚拟环境缺少 pytest 未能启动；按项目已有 `.[test]` 声明安装依赖后重新执行，结果如下。没有修改依赖版本来绕过失败。

| 验证项 | 本次结果 | 能证明什么 |
| --- | --- | --- |
| 默认测试 `python -m pytest -q` | **246 passed, 2 skipped，0.90 秒** | 离线逻辑/回归测试通过；跳过的两项是真实 Windows 集成测试，不计为通过 |
| `python -m pip check` | **No broken requirements found** | 当前环境已安装依赖没有声明冲突 |
| `python -m passport_companion --mock --json status` | 退出码 0，输出虚构歌曲状态 | 本地安装及离线 CLI 路径可运行，不代表真实 Spotify |
| `python -m passport_companion --mock --json press up up` | 退出码 0；依次返回 `seek_zero`、`previous`，均 `ok: true` | Mock 下两次 UP 逻辑可演示，不代表真实控制或实体按键 |

本次未开启 `PASSPORT_RUN_INTEGRATION` / `PASSPORT_RUN_CONTROLS`，未操作真实 Spotify，也未重新请求真实歌曲歌词。没有对设备、真实 Spotify 或歌词服务宣称新的验收通过。

### 历史证据，不是本次复测

[Companion 实测记录](../companion/README.md#实测记录--verification-record) 中保留了 **2026-11-05** 的记录：默认测试 246 passed / 2 skipped，显式真实 Windows 集成 2 passed；记录了元数据、封面、播放/暂停/切歌、非零位置回零及暂停 Seek。这是随项目已有文档提供的历史结果，本次没有重新执行来独立确认。该次真实 LRCLIB 查询为 `none`，不能据此宣称同步歌词实机成功。

## 6. 教授复现与查看入口

从仓库根目录打开 PowerShell，使用 x64 Python 3.12：

```powershell
Set-Location .\companion
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[test]'
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m passport_companion --mock --json status
.\.venv\Scripts\python.exe -m passport_companion --mock --json press up up
.\.venv\Scripts\python.exe -m pip check
```

Mock 运行不需要 Spotify，不访问歌词服务，不控制播放器。真实 Windows 测试有额外条件和副作用，只按 [Companion README](../companion/README.md) 的明确步骤选择执行。

## 7. 交付结论与后续

**本次交付是 Windows 本地原型的源码修复，不是“可在 AI Passport 上使用的完整产品”。** 本轮离线测试、依赖/语法检查和隔离安装冒烟通过，不等于真实 Spotify 或设备验收；源码提交/推送完成情况仍以最终 Git 记录为准。已完成、未实现、未验证、本轮修改与历史记录分开列明。

后续顺序：先补真实同步歌词、重启/广告和稳定性证据并评审 M1，再做设备静态 UI/按键，之后才做局域网联调，最后打包和完整验收。此处仅记录剩余工作，本轮不继续扩展。

## English Summary

This is an **interim submission of an incomplete project**, not a complete MVP or product release. The deliverable includes a local Windows Companion prototype, CLI, offline tests and design documents. Firmware, the physical device UI, LAN services, end-to-end validation and packaging are not implemented/completed.

On **2026-11-07**, the default suite produced **246 passed and 2 skipped**; `pip check` and two offline Mock CLI demonstrations also passed. The skipped tests require explicit real Spotify opt-in. No real player control, live lyric lookup or hardware validation was rerun. The existing **2026-11-05** real-Windows results are retained as historical records only; successful live synced-lyric matching remains unproven.

On **2026-11-08**, the Git workspace HEAD was aligned to `origin/main` at `2580188` while preserving local source edits. The current repair changes UP to acceptance-based arming: adapter-returned native acceptance immediately succeeds as accepted/pending and starts a strict 0–2.000-second inclusive window. Asynchronous missing evidence remains accepted-unconfirmed without disarming or fabricating observation. Explicit track/connection change, rejection or observed wrong state disarms. Second same-track UP must pass the native identity/generation/deadline gate, without extra grace; timeout starts a fresh Seek(0), never an implicit Previous fallback.

Default CLI `press` reports immediate acceptance, not proof of observed completion. Optional `press up --observe` waits up to three seconds at the end for extra `seek_observation` events; watch emits observation events automatically. Preserve physical console down/up/repeat and valid queued presses: batching alone does not prove synthetic input. VT terminals must preserve true key-up/repeat records. `ButtonInputQueue` remains standalone, not integrated into the CLI. Mock is not live or physical-input proof.

The **pre-repair** offline baseline was **44 failed, 290 passed, 2 deselected**. On **2026-11-08**, `python -m pytest -q --tb=short` with `PASSPORT_RUN_INTEGRATION=0` and `PASSPORT_RUN_CONTROLS=0` produced **386 passed, 2 skipped in 0.93 s**; the skips are not passes. Separately, 20 fresh pytest runs of four concurrency cases (callback gate, callback-versus-button thread, observation cancellation/close and full-queue bounded close) yielded **80 passes**, without changing the main-suite total. `pip check`, `compileall src tests`, modified-Python editor diagnostics, source hygiene and `git diff --check` passed; no credential-pattern files were found. Generated wheel/build and temporary verification files were cleaned. A local wheel built with `pip wheel --no-deps --no-index --no-build-isolation` was installed into an isolated `--target`, and `Python -I` asserted imports from that target. Mock `press up --observe` emitted accepted/pending followed by a separate observed event, exit 0. The initially missing declared `setuptools.build_meta` backend was restored using the existing `setuptools>=68` requirement (84.2.1 in the venv), without manifest/runtime-dependency changes. No build artifacts were retained or published. These offline/build results do not establish live or physical-input qualification. Delivery remains source commit/push only; completion is not claimed here and must be established by the final Git record. No GitHub Release, tag, installer, actual Spotify controls, network service or firmware is included. M1 remains unqualified and Issue #1 stays open.
