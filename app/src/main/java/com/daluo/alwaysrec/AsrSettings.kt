package com.daluo.alwaysrec

import android.content.Context

/**
 * 手机端可选的语音识别引擎。
 *
 * 排序即「推荐顺序」，来自 2026-11-07 的三引擎同片盲测与 44 片全面评测：
 * 腾讯 16k_zh 在真实远场录音上准确率最高，百度最快，Groq 需要代理。
 *
 * 2026-11-12 起默认引擎改为百度：腾讯 5 小时免费额度已经跑完（握手 4004），
 * 百度短语音按次计费、免费 5 万次，一天几百片够用很久。腾讯仍保留在列表里，
 * 等控制台开通后付费、或要大模型引擎时随时可以切回去。
 */
enum class AsrEngine(val key: String, val label: String, val note: String) {
    TENCENT(
        "tencent",
        "腾讯实时识别 16k_zh",
        "盲测准确率最高 · 自带句级时间戳\n⚠️ 免费额度已耗尽（4004），需开通后付费",
    ),
    BAIDU(
        "baidu",
        "百度短语音标准版",
        "当前默认 · 免费 5 万次 · 约 1.5 秒/片\ndev_pid=1537 是近场模型，远场后半句易出错",
    ),
    BAIDU_FAST(
        "baidu_fast",
        "百度短语音极速版",
        "官方标称准确率 +15%、速度 ×2\n需在控制台给应用勾选「短语音识别极速版」接口",
    ),
    QWEN(
        "qwen",
        "阿里 qwen3-asr-flash",
        "直接吃 AAC，无需解码 · 支持文本上下文\n当前账号欠费，选中前请确认额度",
    ),
    GROQ(
        "groq",
        "Groq Whisper",
        "可用 prompt 传业务专名，large-v3 准确率最高\n需境外代理，且要防提示词复读（实验性）",
    ),
    ;

    companion object {
        fun from(key: String?): AsrEngine? = entries.firstOrNull { it.key == key }
    }
}

/**
 * 引擎选择的唯一入口。
 *
 * 设计要点：
 *  1. 用户选的引擎如果**没有配凭据**，不能让转写整条链路停摆 —— [effective]
 *     会按推荐顺序自动回落到第一个可用引擎，并在设置页显示「已回落」。
 *  2. 凭据默认由 local.properties → BuildConfig 注入；也允许在设置页
 *     运行时输入覆盖（存本机 SharedPreferences），方便换号而不重新编译。
 *  3. 转写 Worker 与上传 Worker 都只认这里的 [effective]，不会再各写一套。
 */
object AsrSettings {

    /** 出厂默认：走百度免费额度（腾讯免费额度 2026-11 已耗尽，返回 4004）。 */
    val DEFAULT = AsrEngine.BAIDU

    /** 回落顺序：选中的引擎不可用时，按这个顺序找第一个能用的。 */
    private val FALLBACK = listOf(
        AsrEngine.BAIDU,
        AsrEngine.BAIDU_FAST,
        AsrEngine.TENCENT,
        AsrEngine.QWEN,
        AsrEngine.GROQ,
    )

    private const val PREFS = "asr_settings"
    private const val K_ENGINE = "engine"
    private const val K_MIGRATED = "default_migrated_to_baidu"
    private const val K_TENCENT_MODEL = "tencent_engine"
    private const val K_FAIL_ENGINE = "fail_engine"
    private const val K_FAIL_AT = "fail_at"
    private const val SUPPRESS_MS = 30 * 60 * 1000L

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    // ------------------------------------------------------------------ 选择

    /** 用户选的引擎（不保证凭据齐全）。 */
    fun selected(ctx: Context): AsrEngine =
        AsrEngine.from(sp(ctx).getString(K_ENGINE, null)) ?: DEFAULT

    fun select(ctx: Context, engine: AsrEngine) {
        sp(ctx).edit().putString(K_ENGINE, engine.key).apply()
        clearFailure(ctx)
    }

    /**
     * 升级后的一次性默认值迁移。
     *
     * SharedPreferences 会跟着覆盖安装保留，光改 [DEFAULT] 对已经装过旧版的手机
     * 不生效 —— 那些手机里存着 "tencent"，腾讯额度耗尽后会一直走 4004 → 回落。
     * 所以 0.5.0 第一次启动时，把仍停在腾讯的选择切到百度；只做一次，
     * 之后用户自己再选腾讯，不会被反复改回去。
     */
    fun migrateDefault(ctx: Context) {
        val s = sp(ctx)
        if (s.getBoolean(K_MIGRATED, false)) return
        if (selected(ctx) == AsrEngine.TENCENT) select(ctx, AsrEngine.BAIDU)
        s.edit().putBoolean(K_MIGRATED, true).apply()
    }

    /**
     * 运行时失败降权：选中引擎明明配了 Key 但欠费/鉴权失败时，
     * 不能让整条转写链卡在无限重试里（其他引擎明明可用）。
     * 只抑制 30 分钟，恢复后自动重新参与。
     */
    fun markFailed(ctx: Context, engine: AsrEngine, note: String) {
        val fatal = listOf("欠费", "Arrearage", "401", "403", "4005", "未配置", "API Key", "无效", "Key")
        if (fatal.any { note.contains(it, ignoreCase = true) }) {
            sp(ctx).edit()
                .putString(K_FAIL_ENGINE, engine.key)
                .putLong(K_FAIL_AT, System.currentTimeMillis())
                .apply()
        }
    }

    fun clearFailure(ctx: Context) {
        sp(ctx).edit().remove(K_FAIL_ENGINE).remove(K_FAIL_AT).apply()
    }

    private fun isSuppressed(ctx: Context, e: AsrEngine): Boolean {
        val s = sp(ctx)
        return s.getString(K_FAIL_ENGINE, null) == e.key &&
            System.currentTimeMillis() - s.getLong(K_FAIL_AT, 0L) < SUPPRESS_MS
    }

    /** 真正会拿来跑的引擎：选中项不可用或刚失败过，则按推荐顺序回落。 */
    fun effective(ctx: Context): AsrEngine? {
        val chosen = selected(ctx)
        if (isConfigured(ctx, chosen) && !isSuppressed(ctx, chosen)) return chosen
        return FALLBACK.firstOrNull { isConfigured(ctx, it) && !isSuppressed(ctx, it) }
            ?: FALLBACK.firstOrNull { isConfigured(ctx, it) }
    }

    fun isFallback(ctx: Context): Boolean = effective(ctx) != selected(ctx)

    /** 腾讯引擎模型：账号没开通大模型 2.0 时会 4004，默认用有免费额度的标准引擎。 */
    fun tencentModel(ctx: Context): String =
        sp(ctx).getString(K_TENCENT_MODEL, "16k_zh")?.ifBlank { "16k_zh" } ?: "16k_zh"

    fun setTencentModel(ctx: Context, model: String) {
        sp(ctx).edit().putString(K_TENCENT_MODEL, model).apply()
    }

    // ------------------------------------------------------------------ 凭据

    private fun overridden(ctx: Context, field: String): String =
        sp(ctx).getString("ov_$field", null)?.trim().orEmpty()

    fun setCredential(ctx: Context, field: String, value: String) {
        sp(ctx).edit().putString("ov_$field", value.trim()).apply()
    }

    fun hasOverride(ctx: Context, field: String): Boolean = overridden(ctx, field).isNotBlank()

    private fun pick(ctx: Context, field: String, builtIn: String): String =
        overridden(ctx, field).ifBlank { builtIn }

    fun baiduAppId(ctx: Context) = pick(ctx, "baidu_appid", LocalConfig.BAIDU_ASR_APPID)
    fun baiduKey(ctx: Context) = pick(ctx, "baidu_key", LocalConfig.BAIDU_ASR_KEY)
    fun baiduSecret(ctx: Context) = pick(ctx, "baidu_secret", LocalConfig.BAIDU_ASR_SECRET)

    fun tencentAppId(ctx: Context) = pick(ctx, "tencent_appid", LocalConfig.TENCENT_ASR_APPID)
    fun tencentSecretId(ctx: Context) = pick(ctx, "tencent_secret_id", LocalConfig.TENCENT_ASR_SECRET_ID)
    fun tencentSecretKey(ctx: Context) = pick(ctx, "tencent_secret_key", LocalConfig.TENCENT_ASR_SECRET_KEY)

    fun aliyunKey(ctx: Context) = pick(ctx, "dashscope_key", LocalConfig.ALIYUN_API_KEY)
    fun groqKey(ctx: Context) = pick(ctx, "groq_key", LocalConfig.GROQ_KEY)
    fun groqProxy(ctx: Context) = pick(ctx, "groq_proxy", LocalConfig.GROQ_PROXY)
    fun groqModel(ctx: Context) = pick(ctx, "groq_model", DEFAULT_GROQ_MODEL).ifBlank { DEFAULT_GROQ_MODEL }
    fun groqPrompt(ctx: Context) = pick(ctx, "groq_prompt", DEFAULT_GROQ_PROMPT)

    /** 只放名词短语，不写指令句 —— 指令句会被 Whisper 原样复读成转写结果。 */
    const val DEFAULT_GROQ_MODEL = "whisper-large-v3"
    const val DEFAULT_GROQ_PROMPT =
        "中文办公室业务对话。术语：余总、公众号、档案管理系统、上线、推文、" +
            "项目性质、业务系统、流程、提取、文档附件、审核抽查、招投标、报价。"

    fun isConfigured(ctx: Context, e: AsrEngine): Boolean = when (e) {
        AsrEngine.TENCENT ->
            tencentAppId(ctx).isNotBlank() &&
                tencentSecretId(ctx).isNotBlank() &&
                tencentSecretKey(ctx).isNotBlank()

        AsrEngine.BAIDU, AsrEngine.BAIDU_FAST ->
            baiduKey(ctx).isNotBlank() && baiduSecret(ctx).isNotBlank()

        AsrEngine.QWEN -> aliyunKey(ctx).isNotBlank()
        AsrEngine.GROQ -> groqKey(ctx).isNotBlank()
    }

    fun available(ctx: Context): Boolean = effective(ctx) != null

    /** 设置页里给每个引擎看的凭据状态。 */
    fun status(ctx: Context, e: AsrEngine): String = when {
        isConfigured(ctx, e) -> "已配置"
        e == AsrEngine.GROQ -> "缺 API Key（且需代理）"
        e == AsrEngine.QWEN -> "缺 DashScope Key"
        e == AsrEngine.TENCENT -> "缺 AppID / SecretId / SecretKey"
        else -> "缺百度 API Key / Secret Key"
    }

    /** 该引擎需要用户填的凭据字段（field, 提示文字）。 */
    fun credentialFields(e: AsrEngine): List<Pair<String, String>> = when (e) {
        AsrEngine.TENCENT -> listOf(
            "tencent_appid" to "腾讯云 AppID（纯数字）",
            "tencent_secret_id" to "SecretId（AKID 开头）",
            "tencent_secret_key" to "SecretKey（32 位）",
        )

        AsrEngine.BAIDU, AsrEngine.BAIDU_FAST -> listOf(
            "baidu_appid" to "百度语音 AppID（可留空）",
            "baidu_key" to "百度 API Key",
            "baidu_secret" to "百度 Secret Key",
        )

        AsrEngine.QWEN -> listOf("dashscope_key" to "DashScope API Key")
        AsrEngine.GROQ -> listOf(
            "groq_key" to "Groq API Key（gsk_ 开头）",
            "groq_proxy" to "代理 host:port（如 192.168.1.5:7897，可留空）",
            "groq_model" to "模型（默认 whisper-large-v3）",
            "groq_prompt" to "业务专名提示词（留空=用内置）",
        )
    }
}
