package com.daluo.alwaysrec

import kotlin.math.min

/**
 * 段间文本拼接。
 *
 * 背景（2026-11-13 实测 + 外部 FINDINGS 对照）：
 *  - samantha 的 FINAL 会**带上上一段中间结果的较长尾部**，段与段之间必然有重叠；
 *  - 早期实现固定按「尾部 8 字」去重：重叠超过 8 字会留残句，不足 8 字会把正常字删掉；
 *  - 服务端还可能整句回吐（同一句重复下发），需要按内容判重，但不能误杀真实重复
 *    （「对对对」「好的好的」这类是用户真的说了两遍）。
 *
 * 策略：
 *  1. 先求 [acc] 的后缀与 [next] 的前缀的**最长公共长度**（上限 [MAX_OVERLAP] 字），
 *     只去掉这一段，不做固定长度猜测；
 *  2. 剩下的片段若较长（≥ [DEDUP_MIN_LEN]）且已经出现在 [acc] 里，判为整句回吐并丢弃；
 *     短片段一律保留——短重复更可能是真实口语。
 */
internal object TextMerge {

    /** 重叠上限。实测长尾重叠多在 10–18 字，20 留一点余量。 */
    const val MAX_OVERLAP = 20

    /** 短于这个长度的「已存在片段」不当作回吐，避免误杀真实重复。 */
    const val DEDUP_MIN_LEN = 6

    /** acc 的后缀与 next 的前缀的最长公共长度。 */
    fun overlap(acc: String, next: String, maxOverlap: Int = MAX_OVERLAP): Int {
        if (acc.isEmpty() || next.isEmpty()) return 0
        val limit = min(maxOverlap, min(acc.length, next.length))
        for (k in limit downTo 1) {
            if (acc.endsWith(next.substring(0, k))) return k
        }
        return 0
    }

    /**
     * 把 [text] 去重后追加到 [sb]，返回实际追加的片段（没追加则为空串）。
     */
    fun appendDedup(sb: StringBuilder, text: String, maxOverlap: Int = MAX_OVERLAP): String {
        val t = text.trim()
        if (t.isEmpty()) return ""
        val acc = sb.toString()
        if (acc.isEmpty()) {
            sb.append(t)
            return t
        }
        val ov = overlap(acc, t, maxOverlap)
        val add = t.substring(ov)
        if (add.isEmpty()) return ""
        // 整句回吐：长片段已存在就不重复追加；短片段保留（可能是真实重复）
        if (add.length >= DEDUP_MIN_LEN && acc.contains(add)) return ""
        sb.append(add)
        return add
    }
}
