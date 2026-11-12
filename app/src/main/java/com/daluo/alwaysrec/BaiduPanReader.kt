package com.daluo.alwaysrec

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Headers
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * 从百度网盘读文件（网页版接口 + BDUSS cookie）。
 *
 * 只做「下载文本」这一件事：后端把每天的结果写成
 * `<根目录>/_摘要/<day>.json`，App 拉下来渲染。
 * 走网盘而不是 HTTP，是为了不要求手机和电脑在同一网络、也不用公网地址。
 *
 * 两步：
 *   1. `api/filemetas?dlink=1` 拿到临时直链 dlink（需要 cookie + 同 UA）
 *   2. GET dlink（会 302 到 CDN，OkHttp 自动跟随）
 */
class BaiduPanReader(private val cookie: String) {

    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .followRedirects(true)
        .build()

    private val ua =
        "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 " +
            "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"

    private fun headers(referer: String): Headers =
        Headers.Builder()
            .add("Cookie", cookie)
            .add("User-Agent", ua)
            .add("Referer", referer)
            .build()

    /** 返回文件文本；文件不存在、无权限、网络失败都返回 null。 */
    suspend fun downloadText(remotePath: String): String? = withContext(Dispatchers.IO) {
        val target = URLEncoder.encode(JSONArray().put(remotePath).toString(), "UTF-8")
        val url = "https://pan.baidu.com/api/filemetas?dlink=1&app_id=250528" +
            "&clienttype=0&channel=chunlei&web=1&target=$target"

        val dlink = runCatching {
            val req = Request.Builder()
                .url(url)
                .headers(headers("https://pan.baidu.com/disk/home"))
                .get()
                .build()
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string() ?: return@use null
                val j = JSONObject(text)
                if (j.optInt("errno", -1) != 0) return@use null
                val info = j.optJSONArray("info") ?: return@use null
                if (info.length() == 0) return@use null
                info.getJSONObject(0).optString("dlink").takeIf { it.isNotBlank() }
            }
        }.getOrNull() ?: return@withContext null

        runCatching {
            val req = Request.Builder()
                .url(dlink)
                .headers(headers("https://pan.baidu.com/"))
                .get()
                .build()
            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                resp.body?.string()
            }
        }.getOrNull()
    }

    companion object {
        /** 后端回写目录，与 backend/publish.py 的 SUMMARY_DIR 必须一致。 */
        const val SUMMARY_DIR = "_摘要"

        /**
         * 每台设备读自己那一份：`<根目录>/<设备>/_摘要/<day>.json`。
         *
         * 以前所有设备共用 `<根目录>/_摘要/<day>.json`，谁后解析谁覆盖，
         * 主力机会读到备用机的数据（2026-11-06 实测：显示 288 段，实际 484 段）。
         * device 为空时退回老的共享目录，兼容还没升级的后端。
         */
        fun remotePath(day: String, device: String = ""): String {
            val base = LocalConfig.BAIDU_DIR.trimEnd('/')
            val dir = if (device.isBlank()) "$base/$SUMMARY_DIR" else "$base/$device/$SUMMARY_DIR"
            return "$dir/$day.json"
        }

        /** 用本地配置里的网盘凭据构造；没配就返回 null。 */
        fun fromConfig(): BaiduPanReader? {
            if (LocalConfig.BAIDU_BDUSS.isBlank()) return null
            var cookie = "BDUSS=${LocalConfig.BAIDU_BDUSS}"
            if (LocalConfig.BAIDU_STOKEN.isNotBlank()) {
                cookie += "; STOKEN=${LocalConfig.BAIDU_STOKEN}"
            }
            return BaiduPanReader(cookie)
        }
    }
}
