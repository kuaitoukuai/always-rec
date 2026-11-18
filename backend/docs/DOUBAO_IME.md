# 豆包输入法 ASR（逆向链路）接入说明

> 非官方接口，仅供研究与自用。协议随输入法版本变更可能失效，不要用于对外服务。

## 1. 怎么用

### 命令行

```bash
python backend/doubao_ime.py eval_samples/xxx.aac          # 只输出文本
python backend/doubao_ime.py eval_samples/xxx.aac --json   # 文本 + 耗时 + 分段
```

### 作为后端引擎

`backend/asr.py` 的 `build()` 已支持：

```json
{ "asr": { "backend": "doubao_ime" } }
```

或临时探针：

```bash
python backend/engine_matrix.py doubao_ime
```

### 代码里

```python
import doubao_ime
tr = doubao_ime.DoubaoImeASR({"max_chunk_sec": 12, "interval_sec": 0.8})
for seg in tr.transcribe("audio.aac"):
    print(seg.start, seg.end, seg.text)
```

## 2. 它做了什么

| 环节 | 做法 |
|---|---|
| 设备注册 | 模拟 Android 客户端向 `log.snssdk.com` 注册，拿 `device_id` / `cdid` |
| 取 token | `is.snssdk.com/service/settings/v3/` 拿 `app_key`，缓存在 `backend/.doubao_creds.json` |
| 音频编码 | 16 kHz / 单声道 / **Opus 32 kbps / 20 ms 帧**（用 PyAV 的 libopus，不需要 opus.dll） |
| 传输 | `wss://frontier-audio-ime-ws.doubao.com/ocean/api/v1/ws`，Protobuf 封包 |
| 会话 | `StartTask` → `StartSession` → 音频帧（FIRST/MIDDLE/LAST）→ `FinishSession` |
| 结果 | 服务端按 VAD 分句返回多个 `FINAL_RESULT`，客户端**必须逐条拼接**（上游只保留最后一条，已修） |

## 3. Windows 适配踩的坑

| 问题 | 解决 |
|---|---|
| `opuslib` 需要 opus.dll，系统没有 | 伪造 `opuslib` 模块，内部用 PyAV 的 libopus 编码 |
| `miniaudio` 不能解 AAC | 用 PyAV 重采样到 16k/mono/s16 |
| `websockets` 13.x 不再导出 `ClientConnection` | 注入 `websockets.asyncio.client.ClientConnection`，并把 `connect` 指向新实现 |
| 上游只返回最后一句 | 遍历 `transcribe_stream`，拼接所有 `FINAL_RESULT` |
| 30 秒以上音频会被截断/串话 | 按 **≤12 秒**切段（切点选能量最低的 20ms 帧） |
| `concurrency quota exceeded ... value:5` | 串行 + 0.8s 间隔 + 指数退避重试 |

## 4. 实测（10 条真实片段，手机全天录音）

| 片段 | 时长 | 豆包(切段) | Paraformer | SenseVoice |
|---|---:|---:|---:|---:|
| 120446 | 23.8s | 72% | 56% | 89% |
| 123239* | 25.0s | — | — | — |
| 123912 | 31.2s | 80% | 73% | 77% |
| 124056 | 17.0s | 53% | 29% | 25% |
| 111338* | 13.2s | — | — | — |
| 114234 | 30.5s | **33%** | 22% | 20% |
| 115728* | 13.2s | — | — | — |
| 115739* | 11.6s | — | — | — |
| 120417* | 13.2s | — | — | — |
| 122833 | 120.1s | **38%** | 26% | 79% |

`*` 这几条的“参考文本”本身是手机端对噪声的误识别（`clicking`、`waterdripping`、`十个十个`），CER 无意义。

**结论：豆包在这批远场/口袋录音上并不优于 Paraformer，普遍差 10–20 个百分点。**

原因大概率是：豆包输入法的优势有一半在**端侧**（SAMICore 的 AGC + TCN 降噪 + AEC + NN-VAD），逆向接口只拿到云端那一段，等于砍掉了前端。要把这个优势补回来，需要自己做前端增强，而不是换 ASR。

## 5. 什么时候值得用

- 想复现“输入法式”的短句听写（≤12 秒、贴嘴说）——这时它表现最好
- 需要标点、口语顺滑、专名纠错（它会把“评审会”纠成“评标会”，说明有行业词偏置）
- 作为对照组，验证自研链路的效果

**不建议**：作为全天录音的主引擎（长音频要切段、有并发上限、非官方接口不稳定）。

## 6. 风险

1. 协议随时变，输入法升级可能直接失效（当前对应 1.5.5 时代的字段）
2. 设备注册是模拟的，可能触发风控
3. 并发上限 5，大批量必须串行
4. 合规：非官方接口，不要对外提供服务
