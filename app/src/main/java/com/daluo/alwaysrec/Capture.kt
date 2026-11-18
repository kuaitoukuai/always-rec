package com.daluo.alwaysrec

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import java.io.FileOutputStream
import java.io.OutputStream
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/**
 * 采集参数。默认值按「先归档、后解析」调过，通常只需要改这里。
 *
 * 0.6.0 的取向变了：网盘空间和 WiFi 都不是瓶颈，**保真与上下文连贯**才是。
 * 所以码率抬到 96kbps，不再为了省流量把一天的话压成渣。
 *
 * 但**单段不能跟着拉长**：0.6.0 曾把单片放到 30 分钟，结果 7 个手机端引擎和
 * 4 条后端 ASR 路由全都按"一片几十秒"写的（腾讯单连接 5 分钟、豆包网页版
 * WorkManager 10 分钟、阿里/Groq 有体积上限），一个片段都转不出来。
 * 0.6.2 起回到 3 分钟：既能被所有引擎吃下，又比 0.5.x 的 55 秒少切 3 倍接缝。
 *
 * 关于采样率：MDPI 的 18 台安卓机实测表明采样率对功耗没有统计显著影响。
 * 这里保持 16kHz 不是为了省空间，而是因为所有语音识别引擎的标准输入就是 16kHz，
 * 采样率再高对转写没有任何增益，只会让文件变大。
 */
data class RecConfig(
    val sampleRate: Int = 16_000,
    val frameMs: Int = 20,
    /**
     * AAC-LC 码率。96kbps / 16kHz 单声道对语音已经接近透明，约 43MB/小时。
     *
     * 历史数据：2026-11-12 实测 32kbps 的编码失真折合 SNR 21.5dB，
     * 而真实录音的环境信噪比只有 8dB —— 编码噪声比环境噪声低 13dB，
     * 所以 32k→64k 只把总 SNR 从 7.81 抬到 7.99dB。也就是说，
     * **高码率不会让远场噪声里的字变清楚**，它保证的是"以后要回听/换更强的模型时，
     * 手里这份音频本身没有短板"。按这个前提，96kbps 是每天多花几十 MB 的保险。
     */
    val bitRate: Int = 96_000,
    /**
     * 预缓冲：VAD 触发时把这段时间一起写出去，避免切掉话头。
     * 2 秒盖得住"先说'嗯'再开口"，3 秒更稳，代价只是每段多 3 秒。
     */
    val prerollMs: Int = 3_000,
    /** 连续检测到这么多人声才真正起录，用来抵抗关门、碰撞这类瞬时噪声。 */
    val onsetMs: Int = 120,
    /**
     * 静音持续这么久才封片。
     *
     * 0.5.x 是 2.5 秒 —— 一句话一顿就换一个文件，上下文全被切断，
     * 一段十分钟的谈话会变成十几个互相重叠的碎片。
     * 0.6.0 放到 30 秒：谈话中的自然停顿全部留在同一个文件里，
     * 真的没人说话了才收工。跳过的是静音，不是内容。
     */
    val hangoverMs: Int = 30_000,
    /**
     * 单片上限 3 分钟（aac 约 2.2MB；解码成 16k/16bit 单声道 PCM 后约 5.8MB）。
     *
     * 这个值不是随便挑的，它是**所有下游链路里最小那根管子的口径**：
     *   - 腾讯实时识别单连接 5 分钟、百度短语音单次 60 秒（App 内按 55 秒再切）；
     *   - 豆包网页版是 13 秒切段重放，整片推流时长必须留在 WorkManager 10 分钟内；
     *   - 阿里 qwen3-asr 单次 10MB、Groq Whisper 25MB。
     * 3 分钟留足余量，同时比 0.5.x 的 55 秒少 3 倍接缝。
     */
    val maxSegmentMs: Int = 3 * 60_000,
    /** 短于这个时长的碎片直接丢弃，多半是噪声误触发。 */
    val minSegmentMs: Int = 1_000,
    /**
     * true  = 有人声才落盘（跳过长时间静音，适合生活记录）
     * false = 全程连续落盘（一个字都不漏，约 1GB/天）
     */
    val vadEnabled: Boolean = true,
) {
    val frameBytes: Int get() = sampleRate * frameMs / 1000 * 2
    val prerollFrames: Int get() = prerollMs / frameMs
}

/**
 * 轻量能量 VAD：自适应噪声底 + 相对阈值。
 *
 * 为什么不直接上 Silero VAD：那是 DNN，每 20ms 推理一次，24 小时要跑 400 多万次，
 * CPU 唤醒的耗电会盖过它省下的那点存储。常驻场景用纯计算量极小的 GMM/能量法更合适。
 *
 * 想要更高精度可以换成 gkonovalov/android-vad 的 webrtc 模块：
 *   VadWebRTC(SampleRate.SAMPLE_RATE_16K, FrameSize.FRAME_SIZE_320, Mode.VERY_AGGRESSIVE)
 * 接口语义完全一样，换掉 update() 内部实现即可。
 */
class EnergyVad {
    /** 噪声底，用双速跟随：下降快、上升慢，防止持续人声把阈值一直顶高。 */
    private var noiseFloor = 400.0

    /** 返回这一帧是否包含人声。 */
    fun update(pcm: ByteArray, len: Int): Boolean {
        val samples = len / 2
        if (samples <= 0) return false

        var sum = 0.0
        var i = 0
        while (i < samples) {
            val raw = ((pcm[i * 2 + 1].toInt() and 0xFF) shl 8) or (pcm[i * 2].toInt() and 0xFF)
            val s = if (raw >= 0x8000) raw - 0x10000 else raw
            sum += s.toDouble() * s
            i++
        }
        val rms = sqrt(sum / samples)

        noiseFloor = if (rms < noiseFloor) {
            noiseFloor * 0.90 + rms * 0.10
        } else {
            noiseFloor * 0.999 + rms * 0.001
        }

        // 约 +9.5dB 的相对门限，同时设绝对下限防止静音时过度灵敏
        val threshold = max(noiseFloor * 3.0, 800.0)
        return rms > threshold
    }
}

/** 定长帧环形缓冲，用来实现 pre-roll。容量小（8 秒约 256KB），常驻内存无压力。 */
class PcmRing(private val capacity: Int) {
    private val frames = ArrayDeque<ByteArray>(capacity)

    fun push(frame: ByteArray) {
        frames.addLast(frame)
        while (frames.size > capacity) frames.removeFirst()
    }

    fun drainTo(sink: (ByteArray) -> Unit) {
        while (frames.isNotEmpty()) sink(frames.removeFirst())
    }

    /** 清空预缓冲。用于「说满上限被硬切」的情况，否则这 8 秒会被下一段再录一遍。 */
    fun clear() = frames.clear()
}

/**
 * 把 PCM 实时编码成 AAC 并封装成 ADTS。
 *
 * 为什么用 ADTS 而不是 MP4 容器：ADTS 每一帧自带头，文件被截断也仍然可播，
 * 而且 ffmpeg / whisper / 各家云 ASR 都能直接吃，后端零适配成本。
 */
class AacChunkEncoder(
    private val sampleRate: Int,
    private val bitRate: Int,
    private val out: OutputStream,
) {
    private val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
    private val info = MediaCodec.BufferInfo()
    private var ptsUs = 0L
    private var released = false

    var bytesWritten = 0L
        private set

    init {
        val fmt = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, sampleRate, 1).apply {
            setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
            setInteger(MediaFormat.KEY_BIT_RATE, bitRate)
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384)
        }
        codec.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        codec.start()
    }

    fun write(pcm: ByteArray, len: Int) {
        if (released) return
        var offset = 0
        while (offset < len) {
            val idx = codec.dequeueInputBuffer(10_000)
            if (idx < 0) return
            val ib = codec.getInputBuffer(idx) ?: return
            ib.clear()
            val n = min(ib.remaining(), len - offset)
            ib.put(pcm, offset, n)
            codec.queueInputBuffer(idx, 0, n, ptsUs, 0)
            ptsUs += n / 2L * 1_000_000L / sampleRate
            offset += n
            drain(eos = false)
        }
    }

    /** 冲刷编码器并关闭。调用后本实例不可再用。 */
    fun finish() {
        if (released) return
        released = true
        runCatching {
            val idx = codec.dequeueInputBuffer(50_000)
            if (idx >= 0) codec.queueInputBuffer(idx, 0, 0, ptsUs, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
            drain(eos = true)
        }
        runCatching { codec.stop() }
        runCatching { codec.release() }
        runCatching { out.flush() }
        runCatching { out.close() }
    }

    private fun drain(eos: Boolean) {
        var guard = 0
        while (true) {
            val idx = codec.dequeueOutputBuffer(info, if (eos) 10_000 else 0)
            when {
                idx == MediaCodec.INFO_TRY_AGAIN_LATER -> {
                    if (!eos) return
                    // 冲刷阶段允许有限次重试，防止个别机型不退 EOS 造成死循环
                    if (++guard > 100) return
                }

                idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> Unit

                idx >= 0 -> {
                    val ob = codec.getOutputBuffer(idx)
                    val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                    if (ob != null && info.size > 0 && !isConfig) {
                        ob.position(info.offset)
                        ob.limit(info.offset + info.size)
                        val payload = ByteArray(info.size)
                        ob.get(payload)
                        out.write(adtsHeader(payload.size))
                        out.write(payload)
                        bytesWritten += payload.size + 7
                    }
                    codec.releaseOutputBuffer(idx, false)
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return
                }

                // 其他未知负值，直接退出，避免 while 空转
                else -> return
            }
        }
    }

    private fun adtsHeader(payloadLen: Int): ByteArray {
        val frameLen = payloadLen + 7
        val sfi = when (sampleRate) {
            96000 -> 0; 88200 -> 1; 64000 -> 2; 48000 -> 3
            44100 -> 4; 32000 -> 5; 24000 -> 6; 22050 -> 7
            16000 -> 8; 12000 -> 9; 11025 -> 10; 8000 -> 11
            else -> 8
        }
        return byteArrayOf(
            0xFF.toByte(),
            0xF1.toByte(),
            ((1 shl 6) or (sfi shl 2)).toByte(),
            0x40.toByte(),
            ((frameLen shr 3) and 0xFF).toByte(),
            (((frameLen and 0x07) shl 5) or 0x1F).toByte(),
            0xFC.toByte(),
        )
    }
}

data class RecordingState(
    val active: Boolean,
    val segmentId: String? = null,
    val seconds: Int = 0,
)

/**
 * 分片状态机：把连续的 PCM 流切成一段段**上下文完整**的语音。
 *
 * 状态流转：
 *   空闲 --(连续 onsetMs 人声)--> 录音中 --(静音 hangoverMs)--> 空闲
 *   录音中 --(说满 maxSegmentMs)--> 立刻开新文件继续录（无缝，不丢帧、不重复）
 *
 * 预缓冲在 idle 态持续累积最近 prerollMs 的音频，一旦触发就先把它整段吐出来，
 * 这样「开口第一个字」不会被切掉——这是纯触发起录方案最常翻车的地方。
 *
 * 0.6.0 的两处关键修正：
 *  1. 封片后必须清空预缓冲。原来只在"说满上限"时清，结果停顿封片时 ring 里
 *     还留着上一段的尾巴，下一段起录会把它再写一遍 —— 转写出来就是重复句。
 *  2. 达到长度上限时无缝续段，而不是回到 idle 等人声。原来每次硬切都会
 *     丢掉 120ms 起录判据 + 重放 2 秒预缓冲，每个到点封片的接缝都会漏字。
 */
class SegmentEngine(
    private val cfg: RecConfig,
    private val spool: Spool,
    private val onState: (RecordingState) -> Unit,
    /** 一个片段真正落盘（.aac + .meta 都写完）后回调，用于立刻排上传。 */
    private val onCommit: (String) -> Unit = {},
) {
    private companion object {
        /** 少于这么多人声，就当作短促噪声（咳嗽、碰撞），而不是一段谈话。 */
        const val SHORT_UTTERANCE_MS = 4_000L

        /** 短促触发的收尾时间：只为一声响动开出来的文件，不必占满 30 秒。 */
        const val SHORT_HANGOVER_MS = 6_000L
    }

    private val vad = EnergyVad()
    private val ring = PcmRing(cfg.prerollFrames)

    private var encoder: AacChunkEncoder? = null
    private var file: java.io.File? = null
    private var segmentId: String? = null
    private var voiceFrames = 0
    private var silenceFrames = 0
    /** 本段里判定为人声的帧数，用来区分"一段谈话"和"一声咳嗽"。 */
    private var speechFrames = 0
    private var totalFrames = 0
    private var startedAt = 0L
    private var lastTickSecond = 0

    fun onPcm(data: ByteArray, len: Int) {
        if (len <= 0) return
        val frame = data.copyOf(len)
        val speech = if (cfg.vadEnabled) vad.update(frame, frame.size) else true

        val enc = encoder
        if (enc == null) {
            ring.push(frame)
            if (!cfg.vadEnabled) {
                open()
                return
            }
            if (speech) {
                voiceFrames++
                if (voiceFrames * cfg.frameMs >= cfg.onsetMs) open()
            } else {
                voiceFrames = 0
            }
            return
        }

        enc.write(frame, frame.size)
        totalFrames++
        if (speech) {
            silenceFrames = 0
            speechFrames++
        } else {
            silenceFrames++
        }

        // 主界面要看到"正在录 12:34"而不是一个静止的 id
        val sec = (totalFrames.toLong() * cfg.frameMs / 1000).toInt()
        if (sec != lastTickSecond) {
            lastTickSecond = sec
            onState(RecordingState(true, segmentId, sec))
        }

        // 自适应收尾：真在说话就等满 30 秒，只为一声咳嗽/关门触发的就 6 秒收工。
        // 否则 30 秒的 hangover 会把一天里的误触发都变成半分钟静音文件。
        val hang = if (speechFrames.toLong() * cfg.frameMs < SHORT_UTTERANCE_MS) {
            SHORT_HANGOVER_MS
        } else {
            cfg.hangoverMs.toLong()
        }
        val tooLong = totalFrames.toLong() * cfg.frameMs >= cfg.maxSegmentMs
        val hungOver = cfg.vadEnabled && silenceFrames.toLong() * cfg.frameMs >= hang
        if (tooLong) close(byLength = true) else if (hungOver) close(byLength = false)
    }

    /** 服务停止时调用，把当前未写完的片段正常收尾。 */
    fun finish() = close(byLength = false)

    private fun open() {
        val id = spool.newId()
        val f = spool.newAudioFile(id)

        // 个别机型缺 AAC 编码器，或者编码器被其他进程占满时会抛异常。
        // 这里降级处理：丢掉这一段，不要让它把整个采集线程打挂。
        val enc = try {
            AacChunkEncoder(cfg.sampleRate, cfg.bitRate, FileOutputStream(f))
        } catch (_: Throwable) {
            f.delete()
            ring.drainTo { }
            voiceFrames = 0
            return
        }

        encoder = enc
        file = f
        segmentId = id
        voiceFrames = 0
        silenceFrames = 0
        speechFrames = 0
        totalFrames = 0

        // 把预缓冲整段先写进去，补回话头。
        // 时间戳要往回扣：这些音频是在触发之前录的，
        // 直接用"现在"当开始时间，整条时间线会系统性偏晚最多 prerollMs。
        val openedAt = System.currentTimeMillis()
        var preFrames = 0L
        ring.drainTo {
            enc.write(it, it.size)
            totalFrames++
            preFrames++
        }
        startedAt = openedAt - preFrames * cfg.frameMs

        lastTickSecond = 0
        onState(RecordingState(true, id, 0))
    }

    /**
     * 续段：不为任何人声判据服务，纯粹因为上一段写满了 maxSegmentMs。
     *
     * 不复用预缓冲、不清 ring、不改变 startedAt 的连续性 ——
     * 新段的开始时间就是上一段的结束时间，中间一个采样点都不缺。
     */
    private fun openContinuation(at: Long) {
        val id = spool.newId()
        val f = spool.newAudioFile(id)
        val enc = try {
            AacChunkEncoder(cfg.sampleRate, cfg.bitRate, FileOutputStream(f))
        } catch (_: Throwable) {
            f.delete()
            onState(RecordingState(false))
            return
        }

        encoder = enc
        file = f
        segmentId = id
        voiceFrames = 0
        silenceFrames = 0
        // 续段是从"正在连续说话"里切出来的，别因为刚开始几秒就按短促噪声处理
        speechFrames = (SHORT_UTTERANCE_MS / cfg.frameMs).toInt()
        totalFrames = 0
        startedAt = at
        lastTickSecond = 0

        onState(RecordingState(true, id, 0))
    }

    /**
     * 封片。
     *
     * byLength=true 表示「说满 maxSegmentMs」，此时无缝续下一段；
     * byLength=false 表示「静音超时」或服务停止，回到 idle 等下一次人声。
     */
    private fun close(byLength: Boolean = false) {
        val enc = encoder ?: return
        val f = file
        val id = segmentId
        val durationMs = totalFrames.toLong() * cfg.frameMs
        val written = enc.bytesWritten
        val endAt = startedAt + durationMs

        encoder = null
        file = null
        segmentId = null
        voiceFrames = 0
        silenceFrames = 0
        speechFrames = 0
        totalFrames = 0
        enc.finish()

        if (f != null && id != null && durationMs >= cfg.minSegmentMs && written > 0) {
            spool.commit(id, f, durationMs, startedAt, cfg.bitRate, cfg.vadEnabled)
            // 落盘即回调：哪怕这一段是"说满上限被切开的"，也已经可以上传了，
            // 不该等到整场谈话结束（可能几小时后）才触发。
            onCommit(id)
        } else {
            f?.delete()
        }

        // ring 只在 idle 态累积。封片后不清，下一段会把上一段的尾巴再录一遍。
        ring.clear()

        if (byLength) {
            openContinuation(endAt)
        } else {
            onState(RecordingState(false))
        }
    }
}
