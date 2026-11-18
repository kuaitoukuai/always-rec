package com.daluo.alwaysrec

import android.content.Context
import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Headers
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.Locale
import java.util.concurrent.TimeUnit

/** 云盘上某一天的归档情况。 */
data class PanDay(
    val date: String,
    val clips: Int,
    val bytes: Long,
    val txts: Int,
)

/**
 * 云盘归档索引。
 *
 * 只回答一个问题：**云盘上一共有多少天、每天多少段、多大**。
 * 数据全部实时来自网盘 list 接口，不依赖手机端任何记账 ——
 * 手机上的 pending/done 只能代表这台设备，网盘才是所有设备的全集。
 */
data class PanIndex(
    val days: List<PanDay>,
    val scannedAt: Long,
    val error: String = "",
) {
    val totalDays: Int get() = days.size
    val totalClips: Int get() = days.sumOf { it.clips }
    val totalBytes: Long get() = days.sumOf { it.bytes }

    fun today(): PanDay? = days.firstOrNull {
        it.date == java.text.SimpleDateFormat("yyyy-MM-dd", Locale.US)
            .format(java.util.Date())
    }
}

object PanIndexStore {

    private const val CACHE = "pan_index.json"
    private val dateRe = Regex("""(20\d{2}-\d{2}-\d{2})""")

    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(40, TimeUnit.SECONDS)
        .build()

    private val ua =
        "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 " +
            "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"

    /** 缓存：进页面先显示上次结果，再后台刷新。 */
    fun load(ctx: Context): PanIndex? = runCatching {
        val f = File(ctx.filesDir, CACHE)
        if (!f.exists()) return@runCatching null
        val o = JSONObject(f.readText(Charsets.UTF_8))
        val arr = o.optJSONArray("days") ?: JSONArray()
        val days = ArrayList<PanDay>(arr.length())
        for (i in 0 until arr.length()) {
            val d = arr.optJSONObject(i) ?: continue
            days.add(
                PanDay(
                    date = d.optString("date"),
                    clips = d.optInt("clips"),
                    bytes = d.optLong("bytes"),
                    txts = d.optInt("txts"),
                ),
            )
        }
        PanIndex(days, o.optLong("scanned_at"), o.optString("error"))
    }.getOrNull()

    private fun save(ctx: Context, idx: PanIndex) = runCatching {
        val arr = JSONArray()
        idx.days.forEach { d ->
            arr.put(
                JSONObject().apply {
                    put("date", d.date)
                    put("clips", d.clips)
                    put("bytes", d.bytes)
                    put("txts", d.txts)
                },
            )
        }
        val o = JSONObject().apply {
            put("scanned_at", idx.scannedAt)
            put("error", idx.error)
            put("days", arr)
        }
        File(ctx.filesDir, CACHE).writeText(o.toString(), Charsets.UTF_8)
    }

    /**
     * 扫一遍网盘。
     *
     * 目录结构有两种（和 backend/pipeline.py 口径一致）：
     *   /录音记录/<设备>/<日期>/xxx.aac
     *   /录音记录/<日期>/xxx.aac          （最早那台机器的旧布局）
     * 同一天可能分散在多台设备、多个目录里，这里按日期合并。
     *
     * 单目录超过 1000 个文件必须翻页 —— 网盘 list 一次最多 1000 条，
     * 只取首页会让后面的片段"凭空消失"（11-13 单日就有 2400 个文件）。
     */
    /** 单个日期目录的统计 + 目录本身的修改时间，用于判断"要不要重新数一遍"。 */
    private data class DirStat(val mtime: Long, val clips: Int, val bytes: Long, val txts: Int)

    private const val DIR_CACHE = "pan_dirs.json"
    private val dayFmt = java.text.SimpleDateFormat("yyyy-MM-dd", Locale.US)

    suspend fun scan(
        ctx: Context,
        onProgress: ((scannedDirs: Int, days: Int) -> Unit)? = null,
    ): PanIndex = withContext(Dispatchers.IO) {
        if (LocalConfig.BAIDU_BDUSS.isBlank()) {
            return@withContext PanIndex(emptyList(), System.currentTimeMillis(), "未配置网盘凭据（baidu.bduss）")
        }

        try {
            val root = LocalConfig.BAIDU_DIR.trimEnd('/')
            val acc = LinkedHashMap<String, LongArray>() // date -> [clips, bytes, txts]
            val prev = loadDirCache(ctx)
            val next = HashMap<String, DirStat>()
            val today = dayFmt.format(java.util.Date())
            val yesterday = dayFmt.format(java.util.Date(System.currentTimeMillis() - 86_400_000L))
            var scanned = 0

            /**
             * 一个日期目录的处理。
             *
             * 增量：目录的 server_mtime 没变就复用上次的段数/体积（列目录要翻页，
             * 单日 2400 个文件要 3 次请求、几十 KB，11 个日期加起来就是一分多钟）。
             * 今天和昨天强制重扫 —— 网盘的目录 mtime 不一定每次写入都更新，
             * 这两天的数据最可能变化，宁可多花两次请求。
             */
            fun consume(key: String, path: String, date: String, mtime: Long) {
                val hit = prev[key]
                val force = date >= yesterday
                val stat = if (!force && mtime > 0 && hit != null && hit.mtime == mtime) {
                    hit
                } else {
                    countFiles(path, mtime)
                }
                next[key] = stat
                if (stat.clips > 0) {
                    val cur = acc.getOrPut(date) { LongArray(3) }
                    cur[0] += stat.clips
                    cur[1] += stat.bytes
                    cur[2] += stat.txts
                }
                scanned++
                onProgress?.invoke(scanned, acc.size)
            }

            for (item in listAll(root)) {
                if (!item.isDir()) continue
                val name = item.optString("server_filename")
                if (name.isEmpty() || name.startsWith("_")) continue

                val m = dateRe.find(name)
                if (m != null) {
                    // 旧布局：根目录直接是日期目录
                    val p = root + "/" + name
                    consume(p, p, m.groupValues[1], item.optLong("server_mtime"))
                } else {
                    // 新布局：根目录是设备，下一级才是日期
                    val devPath = root + "/" + name
                    for (child in listAll(devPath)) {
                        if (!child.isDir()) continue
                        val cm = dateRe.find(child.optString("server_filename")) ?: continue
                        val p = devPath + "/" + child.optString("server_filename")
                        consume(p, p, cm.groupValues[1], child.optLong("server_mtime"))
                    }
                }
            }

            saveDirCache(ctx, next)

            val days = acc.entries
                .filter { it.value[0] > 0 }
                .map { PanDay(it.key, it.value[0].toInt(), it.value[1], it.value[2].toInt()) }
                .sortedByDescending { it.date }

            // scannedAt 记"完成时间"，不是开始时间 —— 否则进度条转了一分钟，
            // 页面却写着"扫描于 17:30"，看起来像卡住了。
            PanIndex(days, System.currentTimeMillis(), "").also { save(ctx, it) }
        } catch (t: Throwable) {
            val msg = when {
                t.message?.contains("errno=-6") == true -> "网盘登录已失效（BDUSS 过期）"
                t.message?.contains("errno=-9") == true -> "网盘目录不存在"
                else -> "扫描失败：${t.message ?: t.javaClass.simpleName}"
            }
            PanIndex(load(ctx)?.days ?: emptyList(), System.currentTimeMillis(), msg)
        }
    }

    private fun countFiles(path: String, mtime: Long): DirStat {
        var clips = 0
        var bytes = 0L
        var txts = 0
        for (f in listAll(path)) {
            if (f.isDir()) continue
            val n = f.optString("server_filename")
            when {
                n.endsWith(".aac") -> {
                    clips++
                    bytes += f.optLong("size")
                }

                n.endsWith(".txt") -> txts++
            }
        }
        return DirStat(mtime, clips, bytes, txts)
    }

    private fun loadDirCache(ctx: Context): HashMap<String, DirStat> = runCatching {
        val f = File(ctx.filesDir, DIR_CACHE)
        val out = HashMap<String, DirStat>()
        if (!f.exists()) return@runCatching out
        val o = JSONObject(f.readText(Charsets.UTF_8))
        val keys = o.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            val a = o.optJSONArray(k) ?: continue
            out[k] = DirStat(a.optLong(0), a.optInt(1), a.optLong(2), a.optInt(3))
        }
        out
    }.getOrElse { HashMap() }

    private fun saveDirCache(ctx: Context, map: Map<String, DirStat>) = runCatching {
        val o = JSONObject()
        map.forEach { (k, v) ->
            o.put(
                k,
                JSONArray().apply {
                    put(v.mtime)
                    put(v.clips)
                    put(v.bytes)
                    put(v.txts)
                },
            )
        }
        File(ctx.filesDir, DIR_CACHE).writeText(o.toString(), Charsets.UTF_8)
    }

    /** 网盘返回的 isdir 是数字 0/1，不是布尔值 —— 用 optBoolean 会永远得到 false。 */
    private fun JSONObject.isDir(): Boolean =
        optInt("isdir", 0) == 1 || optBoolean("isdir", false)

    // ------------------------------------------------------------------ 网盘 list

    private fun headers(): Headers {
        var cookie = "BDUSS=${LocalConfig.BAIDU_BDUSS}"
        if (LocalConfig.BAIDU_STOKEN.isNotBlank()) {
            cookie += "; STOKEN=${LocalConfig.BAIDU_STOKEN}"
        }
        return Headers.Builder()
            .add("User-Agent", ua)
            .add("Referer", "https://pan.baidu.com/disk/home")
            .add("Cookie", cookie)
            .build()
    }

    private fun query(extra: String): String {
        val base = "app_id=250528&channel=chunlei&web=1&clienttype=0" +
            "&bdstoken=${LocalConfig.BAIDU_BDSTOKEN}"
        return if (extra.isEmpty()) base else "$base&$extra"
    }

    private fun logid(): String {
        val raw = "${System.currentTimeMillis()}.${android.os.Process.myPid()}"
        return Base64.encodeToString(raw.toByteArray(), Base64.NO_WRAP)
    }

    /** 一页最多 1000 条，翻到不满一页为止。 */
    private fun listAll(dir: String): List<JSONObject> {
        val out = ArrayList<JSONObject>()
        var start = 0
        val limit = 1000
        while (true) {
            val url = "https://pan.baidu.com/api/list?" +
                query(
                    "dir=${URLEncoder.encode(dir, "UTF-8")}" +
                        "&order=time&start=$start&limit=$limit&logid=${logid()}",
                )
            val req = Request.Builder().url(url).headers(headers()).get().build()
            val json = client.newCall(req).execute().use { resp ->
                val text = resp.body?.string() ?: "{}"
                JSONObject(text)
            }
            val errno = json.optInt("errno", -1)
            if (errno != 0) {
                // -9 = 目录不存在（旧日期没有目录很正常），其它当错误抛出
                if (errno == -9) return emptyList()
                throw IllegalStateException("list($dir) errno=$errno")
            }
            val arr = json.optJSONArray("list") ?: JSONArray()
            for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { out.add(it) }
            if (arr.length() < limit) break
            start += limit
            if (start > 100_000) break
        }
        return out
    }
}
