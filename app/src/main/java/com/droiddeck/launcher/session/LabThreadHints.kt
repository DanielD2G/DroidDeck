package com.droiddeck.launcher.session

import android.content.Context
import android.os.Build
import android.os.PerformanceHintManager
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.system.Os
import android.util.Log
import androidx.annotation.RequiresApi
import com.droiddeck.launcher.BuildConfig
import com.droiddeck.launcher.agent.AgentGuest
import com.droiddeck.launcher.gpu.SocNames
import com.droiddeck.launcher.wayland.WaylandCompositor
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

internal object LabThreadHints {
    private const val TARGET_NS = 1_000_000_000L / 30
    private const val TAG = "LabThreadHints"
    private var worker: Thread? = null
    @Volatile private var state = "off"
    @Volatile private var reports = 0
    @Volatile private var tids = emptyList<Int>()

    internal fun supported(soc: String) = SocNames.normalizedModel(soc) in setOf("SM8850", "SM8850P")

    internal fun select(pid: Int, before: Map<Int, Long>, after: Map<Int, Long>): List<Int> {
        val active = after.mapNotNull { (tid, ticks) ->
            val delta = ticks - (before[tid] ?: return@mapNotNull null)
            if (tid != pid && delta > 0) tid to delta else null
        }.sortedWith(compareByDescending<Pair<Int, Long>> { it.second }.thenBy { it.first })
        return listOf(pid) + active.take(2).map { it.first }
    }

    internal fun focusedPid(focus: JSONObject?): Int? {
        val app = focus?.optLong("focusedApp") ?: return null
        val window = focus.optLong("focusedWindow")
        if (app <= 0 || app == 769L || window <= 0) return null
        val entries = focus.optJSONArray("focusableWindows") ?: return null
        return (0 until entries.length()).mapNotNull { i ->
            val w = entries.optJSONObject(i) ?: return@mapNotNull null
            w.optInt("pid").takeIf { it > 0 && w.optLong("appId") == app && w.optLong("window") == window }
        }.distinct().singleOrNull()
    }

    internal fun interval(elapsed: Long, frames: Long): Long? =
        if (frames > 0 && elapsed in frames..250_000_000L) elapsed / frames else null

    private fun queues(pid: Int): Map<Int, Long> {
        val root = File("/proc/$pid/task")
        return root.listFiles().orEmpty().mapNotNull { dir ->
            val tid = dir.name.toIntOrNull() ?: return@mapNotNull null
            val line = try { File(dir, "stat").readText() } catch (_: java.io.IOException) { return@mapNotNull null }
            if (!line.startsWith("$tid (vkd3d_queue) ")) return@mapNotNull null
            val fields = line.substringAfter(") ").split(' ')
            tid to (fields[11].toLong() + fields[12].toLong())
        }.toMap()
    }

    @Synchronized
    fun stop() {
        worker?.interrupt()
    }

    private fun reset() {
        stop()
        worker?.join(1000)
        check(worker?.isAlive != true) { "ADPF shutdown pending" }
        worker = null
        state = "off"
        tids = emptyList()
        reports = 0
    }

    @Synchronized
    fun command(context: Context, action: String): JSONObject {
        check(BuildConfig.LAB_ADPF)
        when (action) {
            "off" -> reset()
            "on" -> {
                check(Build.VERSION.SDK_INT >= 31 && supported(SocNames.model()))
                check(SessionPrefs.gameThreadHints(context) && state == "off")
                val pid = checkNotNull(focusedPid(AgentGuest.focus(context))) { "No focused game" }
                check(pid != Process.myPid() && Os.stat("/proc/$pid").st_uid == Process.myUid())
                state = "sampling"
                worker = Thread({ run(context.applicationContext, pid) }, "adpf-lab").apply {
                    isDaemon = true
                    start()
                }
            }
            "status" -> Unit
            else -> error("Expected on, off or status")
        }
        return JSONObject().put("ok", true).put("state", state).put("tids", JSONArray(tids))
            .put("reports", reports).put("targetNs", TARGET_NS).put("bootNs", SystemClock.elapsedRealtimeNanos())
    }

    @RequiresApi(31)
    private fun ready(context: Context, pid: Int, power: PowerManager) =
        !SessionState.suspended && !power.isPowerSaveMode && power.currentThermalStatus == PowerManager.THERMAL_STATUS_NONE &&
            focusedPid(AgentGuest.focus(context)) == pid

    @RequiresApi(31)
    private fun run(context: Context, pid: Int) {
        try {
            val hm = checkNotNull(context.getSystemService(PerformanceHintManager::class.java))
            val power = checkNotNull(context.getSystemService(PowerManager::class.java))
            val before = queues(pid)
            Thread.sleep(750)
            tids = select(pid, before, queues(pid))
            if (Thread.currentThread().isInterrupted || !ready(context, pid, power)) return
            state = "creating"
            val hint = hm.createHintSession(tids.toIntArray(), TARGET_NS)
            if (hint == null) {
                state = "rejected"
                return
            }
            hint.use {
                val until = SystemClock.elapsedRealtime() + 30_000
                var last = WaylandCompositor.gameFrameCount()
                var time = WaylandCompositor.lastGameFrameNs()
                state = "active"
                Log.i(TAG, "active tids=$tids")
                var tick = 0
                while (SystemClock.elapsedRealtime() < until) {
                    Thread.sleep(50)
                    if (++tick % 5 == 0 && !ready(context, pid, power)) break
                    val frames = WaylandCompositor.gameFrameCount()
                    if (frames == last) continue
                    val now = WaylandCompositor.lastGameFrameNs()
                    if (frames != WaylandCompositor.gameFrameCount()) continue
                    val elapsed = now - time
                    if (last > 0) interval(elapsed, frames - last)?.let { duration ->
                        hint.reportActualWorkDuration(duration)
                        reports++
                    }
                    last = frames
                    time = now
                }
            }
        } catch (_: InterruptedException) {
        } catch (e: Exception) {
            state = if (state == "creating") "rejected" else "failed"
            Log.w(TAG, "$state tids=$tids", e)
        } finally {
            if (state != "rejected" && state != "failed") state = "ended"
            Log.i(TAG, "$state reports=$reports")
        }
    }
}
