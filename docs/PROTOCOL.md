# v0.1 局域网协议草案 / LAN Protocol Draft

**Version:** 0.1-draft · **Status:** design contract, not implemented / 设计协议，尚未实现

## 简体中文

### 1. 目的与通道

同一可信任局域网中，Windows Companion 提供：
- **WebSocket** `/ws`：设备与主机之间的状态/歌词/按键消息，UTF-8 JSON 文本帧。
- **HTTP GET** `/cover/{track_rev}.jpg`：设备按需拉取当前歌曲的小尺寸 JPEG。**绝不传音乐音频。**

主机地址在设备上手动配置，端口示例 `8765` 仅为约定的初始默认值，可修改。WebSocket 和 HTTP 均要求认证（例如 `Authorization: Bearer <paired-token>` 请求头）；令牌通过本地配置生成并注入设备，**不得放在仓库或 URL 查询字符串中**。MVP 暂用可信 LAN 的明文 WS/HTTP，并不提供公网安全保证。

### 2. 协议约定

- 所有消息都有 `type` 字段和 `v:1` 版本字段；不识别的类型/版本应拒绝或安全忽略。
- 文本以 UTF-8 编码。固定允许的按键枚举为 `up`、`ok`、`down`；**不得提供任意按键/系统命令执行接口**。
- `track_rev` 是 Companion 本次进程会话内递增的歌曲版本号，切歌即增加；重连时以最新状态为准。
- `position_ms` 和 `duration_ms` 为非负整数，0 ≤ position ≤ duration；若时长未知可设 `duration_ms:null`。
- 大于可配置上限的数据包、字符串、图片必须拒绝或截断；具体上限需在硬件测试后确定。
- `state` 是**完整快照**；`lyrics` 只为当前 `track_rev` 有效，旧版本必须丢弃。
- 服务端可发送 `ack` 通知按键结果；事件的 `id` 用于去重。重连**不得自动重放**未确认的非幂等按键操作。

### 3. 消息示例 (示例字段和歌曲均为虚构)

**设备 → Companion：握手**

```json
{
  "v": 1,
  "type": "hello",
  "device": "ai-passport",
  "name": "Passport Spotify Controller"
}
```

**Companion → 设备：欢迎/版本协商**

```json
{
  "v": 1,
  "type": "welcome",
  "server": "passport-companion",
  "track_rev": 12
}
```

**Companion → 设备：当前完整播放状态**

```json
{
  "v": 1,
  "type": "state",
  "track_rev": 12,
  "player": "spotify",
  "status": "playing",
  "title": "Example Song",
  "artist": "Example Artist",
  "album": "Example Album",
  "position_ms": 68000,
  "duration_ms": 192000,
  "capabilities": {
    "seek": true,
    "previous": true,
    "next": true,
    "play_pause": true
  },
  "cover_path": "/cover/12.jpg"
}
```

`status`：`playing`、`paused`、`stopped`、`disconnected`、`ad`（无法检测时可退化为常规状态）。不存在曲目时，`title`、`artist`、`album` 可为空字符串，`cover_path` 为 `null`。

**Companion → 设备：两行歌词更新**

```json
{
  "v": 1,
  "type": "lyrics",
  "track_rev": 12,
  "mode": "synced",
  "current": "Example current line",
  "next": "Example next line",
  "current_at_ms": 62000
}
```

没有同步歌词：

```json
{
  "v": 1,
  "type": "lyrics",
  "track_rev": 12,
  "mode": "none",
  "current": "",
  "next": "",
  "current_at_ms": null
}
```

不发送整首歌词给微控制器，主机只推送当前行与下一行。对 `lyrics` 消息做 track_rev 校验。

**设备 → Companion：物理按键事件**

```json
{
  "v": 1,
  "type": "input",
  "id": "passport-000042",
  "button": "up"
}
```

这里的 `up` 是**逻辑动作**，不是直接 Seek 或 Previous。Windows Companion 负责 2 秒状态机、实际媒体控制及结果验证。

**Companion → 设备：应答**

```json
{
  "v": 1,
  "type": "ack",
  "id": "passport-000042",
  "ok": true,
  "action": "seek_zero",
  "accepted": true,
  "observed": false,
  "pending": true,
  "reason": null,
  "error": null
}
```

动作可为 `seek_zero`、`previous`、`play_pause`、`next`。这是尚未实现的协议草案：`accepted` 表示原生接受，`observed` 才表示新证据证明效果，`pending` 表示观察仍在进行。Seek 接受即 `ok:true`，不等于已回零；后台观察结束缺证据时仍 `ok:true, accepted:true, observed:false, pending:false`，`reason` 可为 `confirmation_timeout`。不得据此伪造回零快照或撤销 UP 窗口。真正拒绝或观察失败用 `ok:false` 和简短 `error`；其他 transport 动作仍要求观察成功。后续观察通知须关联原事件 `id`，不能当作新的输入重放。不得把异常堆栈或密钥传给设备；本地 CLI 的观察事件不证明此 LAN 协议已实现。

### 4. 进度与歌词一致性

- 主机观察到切歌/暂停/恢复/Seek 的新状态时立即下发 `state`；仅收到控制接受应答不能伪造进度或播放状态。
- 播放期间建议约 **1 Hz** 状态/进度更新；设备可基于收到快照后的本地单调时钟做短时间插值，不依赖两端时钟绝对同步。实际频率需性能测量。
- Companion 用最新已确认的播放位置选取当前/下一句，在行切换时发 `lyrics`。
- 接收新 `track_rev` 后，设备先清空旧歌词/旧封面，再接收属于新版本的内容。
- 封面是 HTTP 二进制图片，与 WebSocket 控制 JSON 分开。HTTP 端需校验令牌、版本、响应大小和 Content-Type。
- 超时断开后 UI 标注离线，不将过时进度持续推进。重连先握手，主机立即发送全量快照及本曲歌词。

### 5. UP 双击控制状态机

维护：已激活的曲目 identity、连接/曲目 generation、`armed_at_monotonic` 与截止时间，初始未激活。
1. 有效 `up` 且**未处于同曲窗口内** → 分发 Spotify Seek(0)；适配器返回原生接受即成功的 accepted/pending，并从此刻进入严格 **0–2.000 秒（含边界）**窗口。
2. 有效 `up` 且**处于同曲窗口内** → 请求 Previous 并消耗窗口；原生实际分发门禁再次校验 identity、generation 和严格截止时间。
3. 观察异步进行，不等待观察才开始计时，不附加分发宽限。缺少新证据是 accepted-unconfirmed，不伪造 observed，不撤销窗口；明确切歌、连接变化、拒绝或观察到错误状态会撤销。
4. 超时后的 UP 重新 Seek(0)。Seek 不支持或被拒绝则明确失败，任何情况下均无隐式 Previous 回退。
5. 有限长度事件 ID 去重，避免网络重发造成“意外上一首”。对 `ok` 和 `down` 同样去重；不能把排队的不同有效事件误当重复事件而丢弃。
6. 暂停 Seek 不改变暂停状态。终端测试保留真实 down/up/repeat；仅成批到达不能证明是合成输入。设备端按键与 LAN 协议仍待实现。

### 6. 错误处理

- **设备离线**：按键不应排队待重连后执行。
- **认证失败**：拒绝连接或返回 401/403，不返回敏感内容。
- **封面失败**：设备显示占位图；状态和按键继续工作。
- **歌词缺失**：使用 `mode:none`；其他功能不受影响。
- **Spotify 关闭/广告/受限能力**：返回明确错误与当前能力信息，不伪造成功。

---

## English

### 1. Transport & trust model

On a **trusted local network**, the Windows Companion exposes **WebSocket `/ws`** for UTF-8 JSON state/lyrics/control messages and **HTTP `GET /cover/{track_rev}.jpg`** for resized album art. These channels **never carry music/audio**. Manually configure the host address. Port `8765` is an editable proposed default.

Both endpoints require a pairing token via the `Authorization: Bearer <paired-token>` header. Never commit/log it or place it in a URL query string. Plain WS/HTTP does **not encrypt** traffic and is suitable only for trusted LANs, not public Internet exposure.

### 2. Schema rules

All JSON messages have `v:1` and `type`. Reject unsupported versions and unsafe payloads. The only permitted button enum values are `up`, `ok`, `down`. No arbitrary command execution. `track_rev` monotonically increases per Companion process on track change; stale cover/lyric updates are ignored. Position and duration use milliseconds; position must be nonnegative and clamped to duration when known. Bound message, string and image sizes after measurement.

`state` is a full snapshot; `lyrics` is associated with a specific track revision. The device sends `input` with a unique event `id`; the Companion returns `ack` with action and result, deduplicating recent IDs. **Do not automatically retry non-idempotent controls on reconnection.**

### 3. Example messages

See the JSON examples in Chinese section 3: they are deliberately fictional and are the **shared v0.1 schema**, not two separate language-specific protocols.

- `hello` → `welcome`: identify device and negotiate v1.
- `state`: player status, title/artist/album, position/duration, capabilities and relative cover path.
- `lyrics`: two selected lyric strings (current and next), `mode:synced` or `mode:none`; never the full lyric file.
- `input`: `up | ok | down` with unique event ID.
- `ack`: report a host action (`seek_zero | previous | play_pause | next`) with separate `accepted`, `observed`, `pending`, `reason` and `error` fields. Accepted Seek is immediately `ok:true, pending:true`; this is not observed completion. A final accepted-unconfirmed result remains `ok:true, observed:false, pending:false`, with a reason such as `confirmation_timeout`. Other transport actions still require observed success. Genuine rejection or observed failure uses `ok:false` and an error. Later observations must correlate to the original input ID without replaying the action. This LAN schema remains a draft; local CLI observation events do not implement it.

### 4. Timing and recovery

Send full state when track/seek/pause/resume changes are observed; an acceptance acknowledgement must not fabricate position or playback state. Target ~1 Hz playback updates initially. The device may interpolate from receipt-time using its own monotonic clock, but must stop on pause/disconnect. Companion selects lyric lines from the latest player timeline and updates them at line boundaries. On track changes clear old art/lyrics immediately; discard stale revisions. HTTP artwork fetches validate token, revision and size. Reconnect always triggers a fresh snapshot and lyric pair. Offline controls are dropped, **not replayed later**.

### 5. UP state machine

Companion maintains armed track identity, connection/track generation and monotonic acceptance time/deadline. First UP dispatches **Seek(0)**; native acceptance returned by the adapter immediately succeeds as accepted/pending and starts a strict **0–2.000-second inclusive** window. A valid same-track second UP requests Previous and consumes the window; actual native dispatch must recheck identity, generation and deadline. Observation runs asynchronously, neither delaying arming nor adding dispatch grace. Missing fresh evidence remains accepted-unconfirmed without fabricating observed success or disarming. Explicit track/connection changes, rejection or an observed wrong state disarm. After timeout, UP starts a fresh Seek(0); there is never an implicit Previous fallback. Debounce device events and deduplicate repeated IDs without dropping distinct valid queued events. Console tests preserve physical down/up/repeat records; batching alone does not prove synthetic input. Seeking while paused must not force playing. Device input and the LAN protocol remain unimplemented.

### 6. Failures

Disconnected devices queue no future commands. Reject invalid authentication. Failed cover shows placeholder; unavailable lyrics use `mode:none`. When Spotify is closed, playback is restricted, or capabilities are missing, acknowledge failure rather than falsely claiming success.
