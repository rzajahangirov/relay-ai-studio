package com.relayai.studio

import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.intellij.openapi.Disposable
import java.io.BufferedReader
import java.io.BufferedWriter
import java.io.File
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.nio.charset.StandardCharsets
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class RelayStudioBackend(
    private val workspacePath: String,
    private val executablePath: String = resolveExecutable()
) : Disposable {

    companion object {
        private fun isWindows(): Boolean =
            System.getProperty("os.name").lowercase().contains("win")

        fun dataRoot(folderName: String): File {
            if (isWindows()) {
                val base = System.getenv("LOCALAPPDATA")
                    ?: File(System.getProperty("user.home"), "AppData\\Local").absolutePath
                return File(base, folderName)
            }
            val xdg = System.getenv("XDG_DATA_HOME")
            val base = if (!xdg.isNullOrBlank()) File(xdg) else File(System.getProperty("user.home"), ".local/share")
            return File(base, folderName)
        }

        fun resolveExecutable(): String {
            val override = System.getenv("RELAY_AI_EXECUTABLE")
            if (!override.isNullOrBlank() && File(override).isFile) return override
            val ext = if (isWindows()) ".exe" else ""
            val primary = File(dataRoot("RelayAIStudio"), "bin${File.separator}relay-ai$ext")
            if (primary.isFile) return primary.absolutePath
            val legacy = File(dataRoot("RzaAI"), "bin${File.separator}ai-work$ext")
            if (legacy.isFile) return legacy.absolutePath
            return "relay-ai$ext"
        }

        fun resolveUiDir(): File {
            val override = System.getenv("RELAY_STUDIO_UI_DIR")
            if (!override.isNullOrBlank() && File(override, "index.html").isFile) return File(override)
            val primary = File(dataRoot("RelayAIStudio"), "studio_ui")
            if (File(primary, "index.html").isFile) return primary
            return File(dataRoot("RzaAI"), "studio_ui")
        }
    }

    private val gson = Gson()
    private val nextId = AtomicInteger(1)
    private val pending = ConcurrentHashMap<Int, CompletableFuture<JsonElement>>()
    private val eventListeners = CopyOnWriteArrayList<(JsonObject) -> Unit>()

    @Volatile
    private var process: Process? = null
    @Volatile
    private var writer: BufferedWriter? = null
    private val startLock = Any()

    fun addEventListener(listener: (JsonObject) -> Unit) {
        eventListeners.add(listener)
    }

    private fun ensureStarted() {
        val current = process
        if (current != null && current.isAlive) return
        synchronized(startLock) {
            val recheck = process
            if (recheck != null && recheck.isAlive) return
            val exeFile = File(executablePath)
            val command = if (exeFile.isFile) exeFile.absolutePath else executablePath
            val cwdFile = File(workspacePath).takeIf { it.isDirectory }
                ?: exeFile.parentFile
                ?: File(System.getProperty("user.home"))
            val pb = ProcessBuilder(command, "studio", "--cwd", cwdFile.absolutePath)
            pb.directory(cwdFile)
            pb.redirectErrorStream(false)
            val proc = pb.start()
            process = proc
            writer = BufferedWriter(OutputStreamWriter(proc.outputStream, StandardCharsets.UTF_8))

            val readerThread = Thread({
                try {
                    BufferedReader(InputStreamReader(proc.inputStream, StandardCharsets.UTF_8)).use { reader ->
                        while (true) {
                            val line = reader.readLine() ?: break
                            val trimmed = line.trim()
                            if (trimmed.isEmpty()) continue
                            handleLine(trimmed)
                        }
                    }
                } catch (_: Throwable) {
                    // Process closed
                } finally {
                    synchronized(startLock) {
                        if (process === proc) {
                            process = null
                            writer = null
                            failPending(IllegalStateException("Relay AI Studio backend closed."))
                        }
                    }
                }
            }, "relay-studio-stdout")
            readerThread.isDaemon = true
            readerThread.start()

            val stderrThread = Thread({
                try {
                    proc.errorStream.bufferedReader(StandardCharsets.UTF_8).use { r ->
                        while (r.readLine() != null) {
                            // drain stderr so subprocess never blocks
                        }
                    }
                } catch (_: Throwable) {
                }
            }, "relay-studio-stderr")
            stderrThread.isDaemon = true
            stderrThread.start()
        }
    }

    private fun handleLine(line: String) {
        val obj = try {
            JsonParser.parseString(line).asJsonObject
        } catch (_: Throwable) {
            return
        }
        val method = obj.get("method")?.asString
        if (method == "studio/event") {
            val params = obj.getAsJsonObject("params") ?: return
            for (listener in eventListeners) {
                try {
                    listener(params)
                } catch (_: Throwable) {
                }
            }
            return
        }
        val idEl = obj.get("id")
        if (idEl != null && idEl.isJsonPrimitive && idEl.asJsonPrimitive.isNumber) {
            val id = idEl.asInt
            val future = pending.remove(id) ?: return
            if (obj.has("error") && obj.get("error").isJsonObject) {
                val msg = obj.getAsJsonObject("error").get("message")?.asString ?: "Backend error"
                future.completeExceptionally(RuntimeException(msg))
            } else {
                future.complete(obj.get("result") ?: JsonObject())
            }
        }
    }

    private fun failPending(err: Throwable) {
        val keys = pending.keys.toList()
        for (k in keys) {
            pending.remove(k)?.completeExceptionally(err)
        }
    }

    fun call(method: String, params: JsonObject = JsonObject()): CompletableFuture<JsonElement> {
        val future = CompletableFuture<JsonElement>()
        try {
            val id = nextId.getAndIncrement()
            val req = JsonObject()
            req.addProperty("jsonrpc", "2.0")
            req.addProperty("id", id)
            req.addProperty("method", method)
            req.add("params", params)
            val line = gson.toJson(req)
            synchronized(startLock) {
                ensureStarted()
                val w = writer ?: throw IllegalStateException("Backend stream closed")
                pending[id] = future
                future.orTimeout(55, TimeUnit.SECONDS).whenComplete { _, _ -> pending.remove(id, future) }
                w.write(line)
                w.newLine()
                w.flush()
            }
        } catch (t: Throwable) {
            future.completeExceptionally(t)
        }
        return future
    }

    override fun dispose() {
        val closing = synchronized(startLock) {
            val owned = process
            process = null
            try {
                writer?.close()
            } catch (_: Throwable) {
            }
            writer = null
            owned
        }
        if (closing != null) {
            Thread({
                if (!closing.waitFor(5, TimeUnit.SECONDS)) closing.destroy()
            }, "relay-studio-shutdown").apply {
                isDaemon = true
                start()
            }
        }
        failPending(IllegalStateException("Relay AI Studio backend disposed."))
    }
}
