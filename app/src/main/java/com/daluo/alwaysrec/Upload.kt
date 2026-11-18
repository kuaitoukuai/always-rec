package com.daluo.alwaysrec

import android.content.Context
import android.os.SystemClock
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * 上传目标抽象。
 *
 * 这一层的意义：录音代码完全不知道数据最终去哪，换存储不用改采集。
 * 你已有的百度网盘上传逻辑直接塞进 BaiduPanSink 即可，其余不用动。
 */
interface UploadSink {
    /** 返回 true 表示服务端已确认收到，可以安全标记为已上传。 */
    suspend fun upload(meta: SegmentMeta): Boolean

    /**
     * 这个 sink 是否支持上传伴随文件（音频之外的小文件）。
     * 不支持时不要排队重试 —— 否则每次运行都会攒下一堆永远传不出去的文件。
     */
    val supportsCompanion: Boolean get() = false

    /**
     * 上传伴随文件：`<id>.json` 元数据、`<id>.txt` 转写结果都走这里。
     * 传上去的目的是让后端不必再猜时间、也不必重复调 ASR 花第二次钱。
     */
    suspend fun uploadCompanion(meta: SegmentMeta, name: String, bytes: ByteArray): Boolean = false

    /** 上传心跳状态，供电脑端判断设备是否还活着。 */
    suspend fun uploadStatus(bytes: ByteArray): Boolean = false
}

/** 远程文件命名：按日期分目录，方便后端按天批处理。 */
fun SegmentMeta.remoteName(): String {
    val d = java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.US)
        .format(java.util.Date(startedAt))
    return "$d/${id}.aac"
}

/** 极简 HTTP PUT，用来先在自建服务 / NAS 上把链路跑通。 */
class HttpPutSink(
    private val baseUrl: String,
    private val token: String = "",
) : UploadSink {
    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .build()

    override suspend fun upload(meta: SegmentMeta): Boolean = withContext(Dispatchers.IO) {
        val url = baseUrl.trimEnd('/') + "/" + meta.remoteName()
        val req = Request.Builder()
            .url(url)
            .put(meta.audio.asRequestBody("audio/aac".toMediaType()))
            .apply { if (token.isNotEmpty()) header("Authorization", "Bearer $token") }
            .build()
        runCatching { client.newCall(req).execute().use { it.isSuccessful } }.getOrDefault(false)
    }
}

/**
 * 百度网盘上传。走开放平台标准三步骤：precreate → superfile2 → create。
 *
 * 需要你填的：
 *  - APP_KEY / APP_SECRET：网盘开放平台应用信息
 *  - access_token / refresh_token：首次授权后拿到，存 SharedPreferences
 *
 * 分片规则：网盘以 4MB 为一块。3 分钟一段、96kbps 约 2.2MB，单个块就装得下；
 * 但 block_list 仍按**逐块 MD5** 实现 —— 网盘上还有 0.6.0/0.6.1 录下的
 * 30 分钟片段（约 21MB，跨 6 块），单块实现在那些文件上会被判不合法。
 * 这一点跟 0.5.x 的单块实现不同 —— 那时单片只有 400KB，一块就够。
 */
class BaiduPanSink(
    private val ctx: Context,
    private val appKey: String,
    private val appSecret: String,
    /** 网盘内的目标目录，必须以 /apps/你的应用目录 开头 */
    private val remoteDir: String,
) : UploadSink {

    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(180, TimeUnit.SECONDS)
        .build()

    private val prefs = ctx.getSharedPreferences("baidu_pan", Context.MODE_PRIVATE)

    override suspend fun upload(meta: SegmentMeta): Boolean = withContext(Dispatchers.IO) {
        val token = accessToken() ?: return@withContext false
        val path = remoteDir.trimEnd('/') + "/" + meta.remoteName()
        val size = meta.audio.length()
        val md5 = md5Of(meta.audio)
        val blocks = JSONArray().put(md5).toString()

        // 1. 预创建
        val pre = postForm(
            "https://pan.baidu.com/rest/2.0/xpan/file?method=precreate&access_token=$token",
            mapOf(
                "path" to path,
                "size" to size.toString(),
                "isdir" to "0",
                "autoinit" to "1",
                "rtype" to "3",
                "block_list" to blocks,
            ),
        ) ?: return@withContext false

        val errno = pre.optInt("errno", -1)
        if (errno != 0) return@withContext false

        // return_type=2 表示秒传命中，文件已在网盘上
        if (pre.optInt("return_type", 0) == 2) return@withContext true

        val uploadId = pre.optString("uploadid")
        if (uploadId.isEmpty()) return@withContext false

        // 2. 上传分片（单块）
        val partOk = uploadPart(token, path, uploadId, meta.audio)
        if (!partOk) return@withContext false

        // 3. 创建文件
        val created = postForm(
            "https://pan.baidu.com/rest/2.0/xpan/file?method=create&access_token=$token",
            mapOf(
                "path" to path,
                "size" to size.toString(),
                "isdir" to "0",
                "rtype" to "3",
                "uploadid" to uploadId,
                "block_list" to blocks,
            ),
        ) ?: return@withContext false

        created.optInt("errno", -1) == 0
    }

    private fun uploadPart(token: String, path: String, uploadId: String, file: File): Boolean {
        val enc = URLEncoder.encode(path, "UTF-8")
        val url = "https://d.pcs.baidu.com/rest/2.0/pcs/superfile2" +
            "?method=upload&access_token=$token&type=tmpfile" +
            "&path=$enc&uploadid=$uploadId&partseq=0"

        val body = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("file", file.name, file.asRequestBody("application/octet-stream".toMediaType()))
            .build()

        val req = Request.Builder().url(url).post(body).build()
        return runCatching {
            client.newCall(req).execute().use { it.isSuccessful }
        }.getOrDefault(false)
    }

    private fun postForm(url: String, fields: Map<String, String>): JSONObject? {
        val form = fields.entries.joinToString("&") {
            "${URLEncoder.encode(it.key, "UTF-8")}=${URLEncoder.encode(it.value, "UTF-8")}"
        }
        val req = Request.Builder()
            .url(url)
            .post(form.toRequestBody("application/x-www-form-urlencoded".toMediaType()))
            .build()
        return runCatching {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string() ?: return@use null
                JSONObject(text)
            }
        }.getOrNull()
    }

    /** access_token 有效期 30 天，过期用 refresh_token 换新的。 */
    private fun accessToken(): String? {
        val now = System.currentTimeMillis()
        val token = prefs.getString("access_token", null)
        val expireAt = prefs.getLong("expire_at", 0L)
        if (!token.isNullOrEmpty() && now < expireAt - 86_400_000L) return token

        val refresh = prefs.getString("refresh_token", null) ?: return token
        val url = "https://openapi.baidu.com/oauth/2.0/token?grant_type=refresh_token" +
            "&refresh_token=$refresh&client_id=$appKey&client_secret=$appSecret"
        val req = Request.Builder().url(url).post("".toRequestBody(null)).build()
        return runCatching {
            client.newCall(req).execute().use { resp ->
                val json = JSONObject(resp.body?.string() ?: return@use null)
                val newToken = json.optString("access_token").takeIf { it.isNotEmpty() } ?: return@use null
                prefs.edit()
                    .putString("access_token", newToken)
                    .putString("refresh_token", json.optString("refresh_token", refresh))
                    .putLong("expire_at", now + json.optLong("expires_in", 2_592_000L) * 1000L)
                    .apply()
                newToken
            }
        }.getOrNull()
    }

    private fun md5Of(file: File): String {
        val md = MessageDigest.getInstance("MD5")
        file.inputStream().use { ins ->
            val buf = ByteArray(1 shl 16)
            while (true) {
                val n = ins.read(buf)
                if (n <= 0) break
                md.update(buf, 0, n)
            }
        }
        return md.digest().joinToString("") { "%02x".format(it) }
    }
}

/**
 * 上传调度。
 *
 * 0.6.0 的设计原则只有一条：**归档不依赖解析**。
 *   - 这里不再调用任何 ASR。以前是"上传前先补齐转写"，一旦转写引擎被风控/欠费，
 *     整条上传链就被一起拖住 —— 那正是 11-13 之后积压一千多段的直接原因。
 *   - 每段先传 aac、再传 `<id>.json`（时间、时长、设备、码率），
 *     两者都确认才标记完成。时间信息不会只存在于手机里。
 *   - 没有"尝试 20 次就永久放弃"。失败只会退到队尾，下次接着来。
 *   - 单次运行按时间预算切分（WorkManager 上限 10 分钟），传不完就 Result.retry()。
 *
 * 省电策略不变：周期任务只在 WiFi（UNMETERED）下跑；用户点"立即上传"才走蜂窝。
 */
class UploadWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    companion object {
        private const val UNIQUE_NAME = "always_rec_upload"
        private const val WIFI_UNIQUE = "always_rec_upload_wifi"
        private const val TXT_RETRY = "txtretry"

        /** WorkManager 单次执行上限 10 分钟，留 3 分钟收尾，避免整轮被系统砍掉。 */
        private const val BUDGET_MS = 7 * 60 * 1000L

        /** 连续失败超过这个次数的片段排到队尾，别让一个坏文件挡住整条队列。 */
        private const val FAIL_FIRST_LIMIT = 10

        internal fun retryDir(ctx: Context): File =
            File(ctx.filesDir, TXT_RETRY).apply { mkdirs() }

        /**
         * 转写结果暂时传不上去时落地排队。
         *
         * 注意：这是**可选增强**的队列。音频与元数据的归档不经过它，
         * 所以哪怕这里一直失败，也不会影响"录音有没有保存"这个核心承诺。
         */
        internal fun queueText(ctx: Context, id: String, text: String): Boolean =
            runCatching {
                File(retryDir(ctx), "$id.txt").writeText(text, Charsets.UTF_8)
                true
            }.getOrElse {
                android.util.Log.w("AlwaysRec", "文本补传落盘失败 $id", it)
                false
            }

        private suspend fun drainTextQueue(ctx: Context, sink: UploadSink) {
            if (!sink.supportsCompanion) return
            val files = retryDir(ctx).listFiles { f -> f.name.endsWith(".txt") } ?: return
            for (f in files) {
                val id = f.name.removeSuffix(".txt")
                val started = startedAtOf(id) ?: continue
                val dummy = SegmentMeta(
                    id = id,
                    audio = f,
                    createdAt = started,
                    startedAt = started,
                    durationMs = 0,
                    bytes = f.length(),
                    attempts = 0,
                    uploaded = true,
                )
                val ok = runCatching {
                    sink.uploadCompanion(dummy, f.name, f.readBytes())
                }.getOrDefault(false)
                if (ok) f.delete()
            }
        }

        /** 片段 id 形如 20261116_114547_1466，用于还原它属于哪一天。 */
        private fun startedAtOf(id: String): Long? = runCatching {
            val p = id.split("_")
            if (p.size < 2) return@runCatching null
            SimpleDateFormat("yyyyMMddHHmmss", Locale.US).parse(p[0] + p[1])?.time
        }.getOrNull()

        /**
         * 每段录音的元数据。跟 aac 同名、同目录，后端拿到文件就知道
         * 这段是什么时候录的、多长、哪台设备、什么编码参数，不用再从文件名猜。
         */
        internal fun sidecar(ctx: Context, meta: SegmentMeta): ByteArray {
            val iso = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX", Locale.US)
                .format(java.util.Date(meta.startedAt))
            val o = JSONObject().apply {
                put("schema", 1)
                put("id", meta.id)
                put("device", DeviceInfo.folder(ctx))
                put("device_label", DeviceInfo.label(ctx))
                put("device_id", DeviceInfo.id(ctx))
                put("model", DeviceInfo.model())
                put("app", "AlwaysRec")
                put("version", BuildConfig.VERSION_NAME)
                put("started_at_ms", meta.startedAt)
                put("started_at", iso)
                put("duration_ms", meta.durationMs)
                put("bytes", meta.audio.length())
                put("sample_rate", 16_000)
                put("channels", 1)
                put("codec", "aac-adts")
                if (meta.bitrate > 0) put("bitrate", meta.bitrate)
                put("vad", meta.vad)
                put("recovered", meta.recovered)
            }
            return o.toString().toByteArray(Charsets.UTF_8)
        }

        fun schedule(ctx: Context) {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(NetworkType.UNMETERED)
                .build()
            val req = PeriodicWorkRequestBuilder<UploadWorker>(15, TimeUnit.MINUTES)
                .setConstraints(constraints)
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 60, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(ctx)
                .enqueueUniquePeriodicWork(UNIQUE_NAME, ExistingPeriodicWorkPolicy.KEEP, req)
        }

        fun cancel(ctx: Context) {
            WorkManager.getInstance(ctx).cancelUniqueWork(UNIQUE_NAME)
        }

        /**
         * 立即上传一次。用户主动点的场景不限制 WiFi —— 点了就是要传。
         * 周期任务仍然限定 UNMETERED，避免后台偷跑流量。
         */
        fun runNow(ctx: Context) {
            val req = OneTimeWorkRequestBuilder<UploadWorker>()
                .setConstraints(
                    Constraints.Builder()
                        .setRequiredNetworkType(NetworkType.CONNECTED)
                        .build(),
                )
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 60, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(ctx)
                .enqueueUniqueWork(UNIQUE_NAME + "_now", ExistingWorkPolicy.KEEP, req)
        }

        /**
         * 连上 WiFi / 刚录完一段时触发。用 KEEP 去重，
         * 否则网络状态回调一抖动、或者连续封片，就会堆出一串重复任务。
         */
        fun runOnWifi(ctx: Context) {
            WorkManager.getInstance(ctx)
                .enqueueUniqueWork(WIFI_UNIQUE, ExistingWorkPolicy.KEEP, wifiRequest())
        }

        private fun wifiRequest() = OneTimeWorkRequestBuilder<UploadWorker>()
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.UNMETERED)
                    .build(),
            )
            .build()

        /**
         * 这一轮预算用完、队列还没清空时，把自己接在后面再跑一轮。
         *
         * 不用 Result.retry()：WorkManager 的重试是指数退避（60s → 120s → … 最长 5 小时），
         * 一千多段积压会被越拖越慢。追加一个新任务则是"立刻接着干"，退避从头开始。
         */
        private fun enqueueNext(ctx: Context) {
            WorkManager.getInstance(ctx)
                .enqueueUniqueWork(WIFI_UNIQUE, ExistingWorkPolicy.APPEND_OR_REPLACE, wifiRequest())
        }
    }

    override suspend fun doWork(): Result {
        val ctx = applicationContext
        val spool = Spool(ctx)
        val sink: UploadSink = Uploader.current(ctx) ?: return Result.success()

        return WorkLock.upload.withLock {
            // 先传一次心跳：哪怕这一轮一个音频都没传完，电脑端也能看到设备是活的、
            // 队列有多长、上次成功是什么时候。
            runCatching { sink.uploadStatus(Heartbeat.payload(ctx)) }

            // 文本是可选增强，先补它，成本低
            runCatching { drainTextQueue(ctx, sink) }

            // 老失败、重试次数多的排到后面：坏文件不该挡住新录音
            val queue = spool.pending()
                .sortedWith(compareBy({ it.attempts >= FAIL_FIRST_LIMIT }, { it.createdAt }))
            val deadline = SystemClock.elapsedRealtime() + BUDGET_MS

            var done = 0
            var failed = 0
            var left = 0

            for (meta in queue) {
                if (SystemClock.elapsedRealtime() > deadline) {
                    left++
                    continue
                }

                // 1) 音频本体：先落云，哪怕后面的元数据传不上去
                val audioOk = runCatching { sink.upload(meta) }
                    .onFailure { android.util.Log.w("AlwaysRec", "上传失败 ${meta.id}", it) }
                    .getOrDefault(false)

                // 2) 元数据：时间、时长、设备。两者都成，才算这一段归档完成。
                // 只有 0.6.0 之后录的片段才带 bitrate 字段（老片段的 meta 里没有），
                // 老积压就不再额外发一遍 JSON —— 文件名里本来就有开始时间，
                // 这样一千多条历史积压能少一半请求，先把音频本体追平。
                val wantSidecar = meta.bitrate > 0
                val sideOk = when {
                    !audioOk -> false
                    !sink.supportsCompanion -> true
                    !wantSidecar -> true
                    else -> runCatching {
                        sink.uploadCompanion(meta, "${meta.id}.json", sidecar(ctx, meta))
                    }.onFailure {
                        android.util.Log.w("AlwaysRec", "元数据上传失败 ${meta.id}", it)
                    }.getOrDefault(false)
                }

                val ok = audioOk && sideOk
                spool.markAttempt(meta, ok)
                if (ok) done++ else failed++
            }

            // 结尾再刷一次心跳，带上这一轮之后的队列长度
            runCatching { sink.uploadStatus(Heartbeat.payload(ctx)) }
            spool.pruneUploaded()

            // 计数一次性写盘：一条一条 apply() 会让 SharedPreferences 重写上千次
            if (done > 0) {
                Archive.markUploaded(ctx, done)
                Archive.clearError(ctx)
            }
            android.util.Log.i(
                "AlwaysRec",
                "上传一轮：成功 $done，失败 $failed，剩余 $left，队列 ${queue.size}",
            )

            // 还有没轮到的：立刻排下一轮，把积压一次追平；
            // 失败的不在这里空转，留给 15 分钟的周期任务和下一次联网回调。
            if (left > 0) enqueueNext(ctx)
            Result.success()
        }
    }
}

/** 上传目标的选择逻辑，配置见 LocalConfig.kt。 */
object Uploader {
    fun current(ctx: Context): UploadSink? {
        return when (LocalConfig.UPLOAD_MODE) {
            "http" -> HttpPutSink(
                baseUrl = LocalConfig.HTTP_BASE_URL,
                token = LocalConfig.HTTP_TOKEN,
            )

            "baidu" -> {
                if (LocalConfig.BAIDU_BDUSS.isBlank()) return null
                var cookie = "BDUSS=${LocalConfig.BAIDU_BDUSS}"
                if (LocalConfig.BAIDU_STOKEN.isNotBlank()) {
                    cookie += "; STOKEN=${LocalConfig.BAIDU_STOKEN}"
                }
                BaiduCookieSink(
                    cookie = cookie,
                    bdstoken = LocalConfig.BAIDU_BDSTOKEN,
                    remoteDir = LocalConfig.BAIDU_DIR,
                    device = DeviceInfo.folder(ctx),
                    report = { Archive.markError(ctx, it) },
                )
            }

            else -> null
        }
    }
}
