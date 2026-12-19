package com.droiddeck.launcher.session

import android.net.Uri
import com.droiddeck.launcher.core.Hashes
import com.droiddeck.launcher.gpu.LinuxVulkanDriverManager
import com.droiddeck.launcher.runtime.LinuxRuntime
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeNotNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File
import java.util.zip.ZipFile

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [28], manifest = Config.NONE)
class GraphicsPackageImportTest {
    private fun packages(): File {
        val path = System.getenv("DD_GRAPHICS_DIST")
        assumeNotNull(path)
        return File(requireNotNull(path))
    }

    @Test fun turnipArchivesImportAsIndependentLinuxDrivers() {
        val dist = packages()
        val manager = LinuxVulkanDriverManager(RuntimeEnvironment.getApplication())
        val ids = listOf("control", "candidate", "compact").map { mode ->
            val archive = File(dist, "turnip-$mode.zip")
            val meta = ZipFile(archive).use { zip ->
                JSONObject(zip.getInputStream(zip.getEntry("meta.json")).readBytes().decodeToString())
            }
            val id = manager.installDriver(Uri.fromFile(archive), archive.name)
            assertTrue(manager.isInstalled(id))
            assertTrue(manager.rendersToDisplayBuffers(id))
            val icd = JSONObject(File(manager.getIcdPath(id)!!).readText()).getJSONObject("ICD")
            assertEquals(meta.getString("librarySha256"), Hashes.sha256(File(icd.getString("library_path"))))
            id
        }
        assertEquals(3, ids.toSet().size)
    }

    @Test fun bothGameProfileAndDirectSwapSupplyBothArchitectures() {
        val dist = packages()
        val context = RuntimeEnvironment.getApplication()
        val protonId = "DD-graphics-test"
        val dir = File(LinuxRuntime.rootDir(context), "root/.local/share/Steam/steamapps/common/$protonId")
        val root = File(dir, "files/lib/wine/vkd3d-proton")
        val names = listOf("d3d12.dll", "d3d12core.dll")
        for (arch in listOf("aarch64-windows", "i386-windows")) {
            File(root, arch).mkdirs()
            for (name in names) File(root, "$arch/$name").writeText("$arch-$name")
        }
        File(dir, "proton").writeText("#!/bin/sh\n")
        File(dir, "version").writeText("1 local-test\n")
        File(root, "version").writeText("original\n")
        for (mode in listOf("control", "candidate")) {
            val wcp = File(dist, "vkd3d-$mode.wcp")
            val pkg = ComponentsManager.importPackage(context, wcp, wcp.name)
            assertEquals("vkd3d", pkg.comp)
            ComponentsManager.setGameComponent(context, "2215430", "vkd3d", pkg.file)
            val rows = File(LinuxRuntime.rootDir(context), "root/.local/share/droiddeck-components/desired.tsv")
                .readLines().map { it.split('\t') }
                .filter { it[0] == "2215430" && it[1] == protonId && it[3] == "vkd3d" }
            val expected = listOf("aarch64-windows", "i386-windows").flatMap { arch ->
                names.map { name -> "files/lib/wine/vkd3d-proton/$arch/$name" }
            }
            assertEquals(expected.toSet(), rows.map { it[4] }.toSet())
            assertTrue(rows.all { it[5] != "-" && it[6] != "-" })
            ComponentsManager.setGameComponent(context, "2215430", "vkd3d", null)
            ComponentsManager.swap(context, protonId, pkg.file)
            for (row in rows) assertEquals(row[5], Hashes.sha256(File(dir, row[4])))
            ZipFile(File(dist, "vkd3d-$mode.zip")).use { zip ->
                for (name in names) {
                    val entry = zip.getEntry("lib/wine/vkd3d-proton/aarch64-windows/$name")
                    val file = File(root, "aarch64-windows/$name")
                    assertTrue(file.readBytes().contentEquals(zip.getInputStream(entry).readBytes()))
                }
            }
        }
        ComponentsManager.restore(context, protonId, "vkd3d", "local-test")
        for (arch in listOf("aarch64-windows", "i386-windows")) {
            for (name in names) assertEquals("$arch-$name", File(root, "$arch/$name").readText())
        }
        assertEquals("original", File(root, "version").readText().trim())
    }
}
