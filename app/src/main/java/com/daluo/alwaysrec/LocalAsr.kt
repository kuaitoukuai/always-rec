package com.daluo.alwaysrec

import android.content.Context
import java.io.File

/**
 * 手机端转写的统一入口（0.4.0 起支持多引擎）。
 *
 * 为什么要有这层：转写散落在两个地方 —— 封片后跑的 [TranscribeWorker]，
 * 以及上传前「补齐文本」的 [UploadWorker]。两边各写一份引擎选择，
 * 就会出现「一个换了百度、另一个还在调欠费的阿里」这种事故
 * （2026-11-06 实际发生过：上传链路每片都向阿里发一次注定失败的请求）。
 *
 * 现在只有一个判断点：[AsrSettings.effective] —— 用户在设置页选的引擎，
 * 凭据不全时自动回落到推荐顺序里第一个可用的引擎，绝不让转写链停摆。
 *
 * 默认引擎：百度短语音（0.5.0 起；腾讯免费额度耗尽后换的，见 [AsrSettings.DEFAULT]）。
 */
object LocalAsr {

    /** 是否有任一可用引擎。两个 Worker 都应该用它先做早退判断。 */
    fun available(ctx: Context): Boolean = AsrSettings.available(ctx)

    /** 实际会使用的引擎（可能已从用户选择回落）。给 UI 显示用。 */
    fun current(ctx: Context): AsrEngine? = AsrSettings.effective(ctx)

    /**
     * 转写一个本地 aac 片段。返回的 ok/text 语义见 [BaiduAsr.AsrResult]：
     *   ok=false          → 这次没结论，可以重试
     *   ok=true,text=null → 调通了，这段确实没人说话（写空串当「已处理」标记）
     */
    suspend fun transcribe(ctx: Context, audio: File): BaiduAsr.AsrResult {
        val engine = AsrSettings.effective(ctx)
            ?: return BaiduAsr.AsrResult(false, null, "未配置任何转写引擎，请到设置页填写凭据")

        val r = when (engine) {
            AsrEngine.TENCENT -> TencentAsr.transcribe(ctx, audio)
            AsrEngine.BAIDU -> BaiduAsr.transcribe(ctx, audio)
            AsrEngine.BAIDU_FAST -> BaiduAsr.transcribe(ctx, audio, fast = true)
            AsrEngine.QWEN -> {
                val a = AliyunAsr.transcribe(audio, AsrSettings.aliyunKey(ctx))
                // 失败原因必须透传，否则 Worker 里连一条日志都打不出来
                BaiduAsr.AsrResult(a.ok, a.text, a.note)
            }
            AsrEngine.GROQ -> GroqAsr.transcribe(ctx, audio)
            AsrEngine.DOUBAO -> DoubaoAsr.transcribe(ctx, audio)
            AsrEngine.DOUBAO_WEB -> DoubaoWebAsr.transcribe(ctx, audio)
        }
        if (r.ok) AsrSettings.clearFailure(ctx)
        else AsrSettings.markFailed(ctx, engine, r.note)
        return r
    }
}
