package com.daluo.alwaysrec

/**
 * 配置入口。
 *
 * ⚠️ 真实凭据不写在这个文件里 —— 开源仓库中的这几个值都是空的。
 *    本机的值放在根目录 local.properties（已被 .gitignore 忽略），
 *    构建时由 app/build.gradle.kts 注入成 BuildConfig 常量。
 *
 * 留空不会崩，只是对应功能不可用：
 *   没有网盘凭据 → 只录音，不上传
 *   没有 dashscope key → 不转写，不生成概要
 */
object LocalConfig {

    // ---- 自建 HTTP（可留空）----
    const val HTTP_BASE_URL = ""
    const val HTTP_TOKEN = ""

    // ---- 百度网盘（网页版接口，无需 appKey）----
    val BAIDU_BDUSS: String = BuildConfig.BAIDU_BDUSS
    val BAIDU_STOKEN: String = BuildConfig.BAIDU_STOKEN
    val BAIDU_BDSTOKEN: String = BuildConfig.BAIDU_BDSTOKEN

    /**
     * 网盘根目录。每台设备会在它下面建自己的子目录：
     *   /录音记录/<设备名>/2026-11-06/xxx.aac
     * 必须是普通目录；不要用 /apps/（那是「我的应用数据」，客户端默认不显示）。
     */
    const val BAIDU_DIR = "/录音记录"

    // ---- 阿里云百炼（已欠费，仅保留兼容）----
    /** 同一个 key 既用于 qwen3-asr-flash 转写，也用于 qwen-plus 摘要 */
    val ALIYUN_API_KEY: String = BuildConfig.DASHSCOPE_KEY

    // ---- 百度智能云「短语音识别标准版」（手机端自己转写）----
    /**
     * 电脑端一直在用的同一套凭据。手机直接 POST vop.baidu.com/server_api，
     * 不需要电脑参与：录音封片 → 本机 aac 解码成 16k PCM → 识别 → 落本地 txt。
     * 免费额度 5 万次 / 5 QPS，按「次」计费，一片一次。
     */
    val BAIDU_ASR_APPID: String = BuildConfig.BAIDU_ASR_APPID
    val BAIDU_ASR_KEY: String = BuildConfig.BAIDU_ASR_KEY
    val BAIDU_ASR_SECRET: String = BuildConfig.BAIDU_ASR_SECRET

    /** 手机端自己转写的能力是否可用。 */
    val canTranscribeLocally: Boolean
        get() = BAIDU_ASR_KEY.isNotBlank() && BAIDU_ASR_SECRET.isNotBlank()

    // ---- 腾讯云「实时语音识别」（0.4.0 的默认引擎，0.5.0 起改为备用）----
    /**
     * 与 backend/config.json::asr.tencent 是同一套凭据：
     * AppID（纯数字）+ SecretId（AKID 开头）+ SecretKey（32 位，创建时才能看到）。
     * 默认引擎 16k_zh 每月有 5 小时免费额度；大模型 2.0 引擎需控制台开通后付费。
     */
    val TENCENT_ASR_APPID: String = BuildConfig.TENCENT_ASR_APPID
    val TENCENT_ASR_SECRET_ID: String = BuildConfig.TENCENT_ASR_SECRET_ID
    val TENCENT_ASR_SECRET_KEY: String = BuildConfig.TENCENT_ASR_SECRET_KEY

    // ---- Groq Whisper（实验性，需代理）----
    val GROQ_KEY: String = BuildConfig.GROQ_KEY
    val GROQ_PROXY: String = BuildConfig.GROQ_PROXY

    // ---- DeepSeek（手机端生成概要）----
    val DEEPSEEK_KEY: String = BuildConfig.DEEPSEEK_KEY
    val DEEPSEEK_MODEL: String = BuildConfig.DEEPSEEK_MODEL

    val canSummarizeLocally: Boolean
        get() = DEEPSEEK_KEY.isNotBlank()

    /** "none" / "http" / "baidu"。有网盘凭据就自动走网盘。 */
    val UPLOAD_MODE: String = when {
        BAIDU_BDUSS.isNotBlank() -> "baidu"
        HTTP_BASE_URL.isNotBlank() -> "http"
        else -> "none"
    }
}
