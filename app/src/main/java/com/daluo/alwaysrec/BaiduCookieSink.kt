package com.daluo.alwaysrec

import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Headers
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
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * 百度网盘上传 —— 网页版接口 + BDUSS cookie。
 *
 * 为什么不用开放平台 OAuth：开放平台要 appKey/appSecret + 授权码流程，
 * 个人开发者审核麻烦；网页版接口（app_id=250528）只要 BDUSS + bdstoken，
 * 跟 baidu_upload.py 那套完全一致，后端和 App 可以共用同一份 cookie。
 *
 * 目录必须是普通目录（如 /录音记录）。/apps/ 是「我的应用数据」，
 * 网盘客户端默认不显示，用户会找不到文件。
 */
class BaiduCookieSink(
    /** 形如 "BDUSS=xxx; STOKEN=yyy" */
    private val cookie: String,
    private val bdstoken: String,
    /** 网盘目标根目录，如 /录音记录 */
    private val remoteDir: String,
    /** 设备名，用于隔离不同手机的数据；留空则沿用旧布局 */
    private val device: String = "",
    /** 失败原因回传（给首页和心跳用）；默认丢弃。 */
    private val report: (String) -> Unit = {},
) : UploadSink {

    private companion object {
        /** 网盘固定按 4MB 分块；block_list 必须是每一块的 MD5。 */
        const val BLOCK = 4 * 1024 * 1024
    }

    /** 音频与转写的落地目录：/根/设备/日期 */
    private fun dayDir(ts: Long): String {
        val base = remoteDir.trimEnd('/')
        val day = dayFmt.format(Date(ts))
        return if (device.isBlank()) "$base/$day" else "$base/$device/$day"
    }

    /** 心跳目录：/根/_状态/设备.json，每台设备一个文件 */
    private fun statusName(): String =
        if (device.isBlank()) "device.json" else "$device.json"

    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(180, TimeUnit.SECONDS)
        .build()

    private val ua =
        "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 " +
            "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"

    private val dayFmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    override suspend fun upload(meta: SegmentMeta): Boolean = withContext(Dispatchers.IO) {
        uploadFile(meta.audio, dayDir(meta.startedAt), "${meta.id}.aac")
    }

    /** 把转写文本一起传上去，后端就不用重复调 ASR 了。 */
    override val supportsCompanion: Boolean get() = true

    override suspend fun uploadCompanion(
        meta: SegmentMeta,
        name: String,
        bytes: ByteArray,
    ): Boolean = withContext(Dispatchers.IO) {
        val dir = dayDir(meta.startedAt)
        // 用独立临时文件：补传时 meta.audio 本身就是那份待补传的 txt，
        // 直接写它会把自己删掉
        val tmp = File.createTempFile("companion", ".txt")
        try {
            tmp.writeBytes(bytes)
            uploadFile(tmp, dir, name)
        } catch (t: Throwable) {
            false
        } finally {
            tmp.delete()
        }
    }

    /** 心跳按设备分开存，电脑端扫 _状态 目录就能列出所有在线设备。 */
    override suspend fun uploadStatus(bytes: ByteArray): Boolean = withContext(Dispatchers.IO) {
        val tmp = File.createTempFile("status", ".json")
        try {
            tmp.writeBytes(bytes)
            uploadFile(tmp, "$remoteDir/_状态", statusName(), silent = true)
        } catch (t: Throwable) {
            false
        } finally {
            tmp.delete()
        }
    }

    /** 真正的上传实现，aac / json / txt 共用。 */
    private fun uploadFile(
        file: File,
        dir: String,
        remoteName: String,
        silent: Boolean = false,
    ): Boolean {
        val where = if (silent) "" else remoteName
        fun fail(msg: String): Boolean {
            if (!silent) report(msg)
            android.util.Log.w("AlwaysRec", "网盘失败[$where] $msg")
            return false
        }

        return runCatching {
            val remotePath = "$dir/$remoteName"
            if (!ensureDir(dir)) return fail("目录创建失败，可能是 BDUSS 失效或被风控")

            val size = file.length()
            if (size <= 0) return fail("本地文件是空的")

            // 逐块 MD5：3 分钟一段约 2.2MB，单块就够；保留逐块实现以兼容
            // 0.6.0/0.6.1 留下的 30 分钟片段（约 21MB，跨 6 块）。
            // 0.5.x 只算整文件 MD5，文件一旦超过 4MB 就会被网盘判为 block_list 不合法。
            val blocks = blockList(file)
            val blockJson = JSONArray().apply { blocks.forEach { put(it) } }.toString()

            val pre = postForm(
                "https://pan.baidu.com/api/precreate?${query(extra = "logid=${logid()}")}",
                mapOf(
                    "path" to remotePath,
                    "size" to size.toString(),
                    "isdir" to "0",
                    "autoinit" to "1",
                    "block_list" to blockJson,
                    "rtype" to "1",
                ),
            ) ?: return fail("网盘无响应（precreate 超时或网络不可用）")

            val errno = pre.optInt("errno", -1)
            if (errno != 0 && errno != -8) return fail("预创建失败：${describe(errno)}")

            val uploadId = pre.optString("uploadid")
            if (uploadId.isEmpty()) return true // 秒传命中，文件已在网盘上

            if (!uploadParts(remotePath, uploadId, file)) {
                return fail("分片上传失败（${blocks.size} 块 / ${size / 1024} KB）")
            }

            val created = postForm(
                "https://pan.baidu.com/api/create?" +
                    query(extra = "isdir=0&rtype=1&logid=${logid()}"),
                mapOf(
                    "path" to remotePath,
                    "size" to size.toString(),
                    "uploadid" to uploadId,
                    "block_list" to blockJson,
                    "local_mtime" to (System.currentTimeMillis() / 1000).toString(),
                ),
            ) ?: return fail("网盘无响应（create）")

            val cerr = created.optInt("errno", -1)
            if (cerr != 0) return fail("提交失败：${describe(cerr)}")
            true
        }.getOrElse {
            fail("上传异常：${it.message ?: it.javaClass.simpleName}")
        }
    }

    // ---------- 内部 ----------

    private fun headers(referer: String = "https://pan.baidu.com/disk/home"): Headers =
        Headers.Builder()
            .add("User-Agent", ua)
            .add("Referer", referer)
            .add("Cookie", cookie)
            .build()

    private fun query(extra: String = ""): String {
        val base = "app_id=250528&channel=chunlei&web=1&clienttype=0&bdstoken=$bdstoken"
        return if (extra.isEmpty()) base else "$base&$extra"
    }

    private fun logid(): String {
        val raw = "${System.currentTimeMillis()}.${android.os.Process.myPid()}"
        return Base64.encodeToString(raw.toByteArray(), Base64.NO_WRAP)
    }

    private fun bduss(): String =
        cookie.substringAfter("BDUSS=", "").substringBefore(";").trim()

    private fun dirExists(dir: String): Boolean {
        val url = "https://pan.baidu.com/api/list?" +
            query("dir=${enc(dir)}&order=time&start=0&limit=1&logid=${logid()}")
        val req = Request.Builder().url(url).headers(headers()).get().build()
        return runCatching {
            client.newCall(req).execute().use { resp ->
                val j = JSONObject(resp.body?.string() ?: "{}")
                j.optInt("errno", -1) == 0
            }
        }.getOrDefault(false)
    }

    /**
     * 已确认存在的远端目录。
     *
     * 每个文件都从根逐级 list + create，一天一千段就是三千次多余请求，
     * 既慢又更容易触发风控。网盘目录在本次进程内不会消失，缓存住即可。
     */
    private val ensuredDirs = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()

    /**
     * 逐级建目录。任何一级建不出来就返回 false ——
     * 以前这里不看返回值，结果是"目录不存在 → precreate 失败 → 只留下一个空目录"，
     * 在网盘上看起来像传了、其实一个文件都没有。
     */
    private fun ensureDir(dir: String): Boolean {
        if (ensuredDirs.contains(dir)) return true
        var cur = ""
        for (part in dir.trim('/').split("/").filter { it.isNotEmpty() }) {
            cur += "/$part"
            if (dirExists(cur)) continue
            val created = postForm(
                "https://pan.baidu.com/api/create?${query("isdir=1&rtype=1&logid=${logid()}")}",
                mapOf(
                    "path" to cur,
                    "isdir" to "1",
                    "block_list" to "[]",
                    "local_mtime" to (System.currentTimeMillis() / 1000).toString(),
                ),
            ) ?: return false
            // -8 = 已存在（并发/缓存导致 dirExists 看不到），算成功
            val e = created.optInt("errno", -1)
            if (e != 0 && e != -8) return false
        }
        ensuredDirs.add(dir)
        return true
    }

    private fun postForm(url: String, fields: Map<String, String>): JSONObject? {
        val form = fields.entries.joinToString("&") { "${enc(it.key)}=${enc(it.value)}" }
        val req = Request.Builder()
            .url(url)
            .headers(headers())
            .post(form.toRequestBody("application/x-www-form-urlencoded".toMediaType()))
            .build()
        return runCatching {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string() ?: return@use null
                JSONObject(text)
            }
        }.getOrNull()
    }

    /** 按 4MB 逐块上传，partseq 从 0 递增。 */
    private fun uploadParts(remotePath: String, uploadId: String, file: File): Boolean {
        val buf = ByteArray(BLOCK)
        file.inputStream().use { ins ->
            var seq = 0
            while (true) {
                val n = readFully(ins, buf)
                if (n <= 0) break
                val chunk = if (n == buf.size) buf else buf.copyOf(n)
                if (!uploadPart(remotePath, uploadId, seq, chunk)) return false
                seq++
            }
        }
        return true
    }

    private fun uploadPart(remotePath: String, uploadId: String, seq: Int, bytes: ByteArray): Boolean {
        val url = "https://d.pcs.baidu.com/rest/2.0/pcs/superfile2" +
            "?method=upload&app_id=250528&channel=chunlei&clienttype=0&web=1" +
            "&BDUSS=${enc(bduss())}" +
            "&path=${enc(remotePath)}&uploadid=${enc(uploadId)}" +
            "&uploadsign=0&partseq=$seq"

        val body = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart(
                "file", "blob",
                bytes.toRequestBody("application/octet-stream".toMediaType()),
            )
            .build()

        val req = Request.Builder().url(url).headers(headers()).post(body).build()
        return runCatching {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string() ?: ""
                text.contains("\"md5\"") || runCatching {
                    JSONObject(text).optInt("errno", -1) == 0
                }.getOrDefault(false)
            }
        }.getOrDefault(false)
    }

    /** InputStream.read 不保证一次填满，尤其是 4MB 的大块。 */
    private fun readFully(ins: java.io.InputStream, buf: ByteArray): Int {
        var off = 0
        while (off < buf.size) {
            val n = ins.read(buf, off, buf.size - off)
            if (n <= 0) break
            off += n
        }
        return off
    }

    /** 逐块 MD5，块大小必须与网盘一致（4MB），最后一块可以不足 4MB。 */
    private fun blockList(file: File): List<String> {
        val out = ArrayList<String>()
        val buf = ByteArray(BLOCK)
        file.inputStream().use { ins ->
            while (true) {
                val n = readFully(ins, buf)
                if (n <= 0) break
                out.add(md5Of(buf, n))
            }
        }
        return out
    }

    private fun md5Of(buf: ByteArray, len: Int): String {
        val md = MessageDigest.getInstance("MD5")
        md.update(buf, 0, len)
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    /**
     * 网盘错误码翻译成人话。
     * 这些码对应的处理方式完全不同，混成一句"上传失败"等于没告诉用户任何东西。
     */
    private fun describe(errno: Int): String = when (errno) {
        -6 -> "登录已失效（BDUSS 过期），需要重新抓 cookie"
        -7 -> "同名文件已存在"
        -8 -> "同名文件已存在"
        -9 -> "目标目录不存在"
        -10 -> "网盘容量已满"
        2 -> "参数错误"
        12 -> "被限流或批量操作部分失败，稍后重试"
        111 -> "其他错误（111），稍后重试"
        31066 -> "文件繁忙，稍后重试"
        31326 -> "触发网盘风控，稍后或换网络重试"
        else -> "errno=$errno"
    }

    private fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")
}
