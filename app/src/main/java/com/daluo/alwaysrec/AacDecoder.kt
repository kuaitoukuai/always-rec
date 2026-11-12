package com.daluo.alwaysrec

import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * 把本机录的 ADTS AAC 解成 16k 单声道 16bit PCM。
 *
 * 为什么需要这一步：百度短语音识别只吃 pcm/wav/amr/m4a，不吃 aac；
 * 电脑端是用 PyAV 转的，手机上没有 ffmpeg，只能用系统自带的 MediaCodec 解。
 *
 * 录音编码参数固定为 16kHz/单声道，所以解出来直接就是目标格式，
 * 不做重采样 —— 重采样是这条链上最容易引入杂音的地方。
 */
object AacDecoder {

    /** 解码失败（文件损坏、设备缺解码器）返回 null，调用方按「这段没内容」处理。 */
    fun decodeToPcm(file: File): ByteArray? {
        if (!file.exists() || file.length() < 512) return null

        val extractor = MediaExtractor()
        var codec: MediaCodec? = null
        try {
            extractor.setDataSource(file.absolutePath)

            var track = -1
            var format: MediaFormat? = null
            for (i in 0 until extractor.trackCount) {
                val f = extractor.getTrackFormat(i)
                val mime = f.getString(MediaFormat.KEY_MIME) ?: continue
                if (mime.startsWith("audio/")) {
                    track = i
                    format = f
                    break
                }
            }
            if (track < 0 || format == null) return null
            extractor.selectTrack(track)

            val mime = format.getString(MediaFormat.KEY_MIME) ?: return null
            val channels = runCatching { format.getInteger(MediaFormat.KEY_CHANNEL_COUNT) }
                .getOrDefault(1)

            val dec = MediaCodec.createDecoderByType(mime)
            codec = dec
            dec.configure(format, null, null, 0)
            dec.start()

            val out = ByteArrayOutputStream(1 shl 20)
            val info = MediaCodec.BufferInfo()
            var inputDone = false
            var outputDone = false
            var timedOut = false
            val timeoutUs = 10_000L
            // 死锁兜底：损坏的 aac（进程被杀时写了一半）可能永远等不到 EOS，
            // 没有这个期限就会在 Worker 里卡死，后面所有片段都排不上。
            val deadline = System.currentTimeMillis() + 60_000

            while (!outputDone) {
                if (System.currentTimeMillis() > deadline) {
                    // 超时拿到的只是半截 PCM，直接当成功会把「缺尾巴」的转写
                    // 永久写进缓存。交给上层按可重试失败处理。
                    android.util.Log.w("AlwaysRec", "解码超时，丢弃半截 PCM：${file.name}")
                    timedOut = true
                    break
                }
                if (!inputDone) {
                    val inIdx = dec.dequeueInputBuffer(timeoutUs)
                    if (inIdx >= 0) {
                        val buf = dec.getInputBuffer(inIdx)
                        if (buf == null) {
                            dec.queueInputBuffer(inIdx, 0, 0, 0, 0)
                        } else {
                            val size = extractor.readSampleData(buf, 0)
                            if (size < 0) {
                                dec.queueInputBuffer(
                                    inIdx, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM,
                                )
                                inputDone = true
                            } else {
                                dec.queueInputBuffer(inIdx, 0, size, extractor.sampleTime, 0)
                                extractor.advance()
                            }
                        }
                    }
                }

                when (val outIdx = dec.dequeueOutputBuffer(info, timeoutUs)) {
                    MediaCodec.INFO_TRY_AGAIN_LATER -> Unit
                    MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> Unit
                    else -> if (outIdx >= 0) {
                        val buf = dec.getOutputBuffer(outIdx)
                        if (buf != null && info.size > 0) {
                            val chunk = ByteArray(info.size)
                            buf.position(info.offset)
                            buf.get(chunk)
                            out.write(chunk)
                        }
                        dec.releaseOutputBuffer(outIdx, false)
                        if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) outputDone = true
                    }
                }
            }

            val raw = out.toByteArray()
            if (timedOut) return null
            // 解出来不到 0.1 秒，基本等于没解出来；当成失败，交给上层标记已处理
            if (raw.size < 3_200) return null
            return if (channels > 1) downmix(raw, channels) else raw
        } catch (_: Throwable) {
            return null
        } finally {
            runCatching { codec?.stop() }
            runCatching { codec?.release() }
            runCatching { extractor.release() }
        }
    }

    /** 立体声取平均降成单声道。正常情况下不会走到这里。 */
    private fun downmix(pcm: ByteArray, channels: Int): ByteArray {
        val frames = pcm.size / (2 * channels)
        val out = ByteArray(frames * 2)
        var o = 0
        for (i in 0 until frames) {
            var sum = 0
            for (c in 0 until channels) {
                val p = (i * channels + c) * 2
                val v = ((pcm[p + 1].toInt() and 0xFF) shl 8) or (pcm[p].toInt() and 0xFF)
                sum += if (v >= 0x8000) v - 0x10000 else v
            }
            val avg = sum / channels
            out[o++] = (avg and 0xFF).toByte()
            out[o++] = ((avg shr 8) and 0xFF).toByte()
        }
        return out
    }
}
