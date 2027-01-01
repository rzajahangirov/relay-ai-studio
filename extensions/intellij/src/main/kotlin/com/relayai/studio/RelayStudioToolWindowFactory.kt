package com.relayai.studio

import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.intellij.diff.DiffContentFactory
import com.intellij.diff.DiffManager
import com.intellij.diff.requests.SimpleDiffRequest
import com.intellij.ide.ui.LafManagerListener
import com.intellij.openapi.Disposable
import com.intellij.openapi.application.ApplicationManager
import com.intellij.openapi.fileChooser.FileChooser
import com.intellij.openapi.fileChooser.FileChooserDescriptor
import com.intellij.openapi.fileEditor.FileEditorManager
import com.intellij.openapi.fileEditor.FileEditorManagerEvent
import com.intellij.openapi.fileEditor.FileEditorManagerListener
import com.intellij.openapi.ide.CopyPasteManager
import com.intellij.openapi.project.DumbAware
import com.intellij.openapi.project.Project
import com.intellij.openapi.util.Disposer
import com.intellij.openapi.util.Key
import com.intellij.openapi.vfs.LocalFileSystem
import com.intellij.openapi.wm.ToolWindow
import com.intellij.openapi.wm.ToolWindowFactory
import com.intellij.ui.content.ContentFactory
import com.intellij.ui.jcef.JBCefApp
import com.intellij.ui.jcef.JBCefBrowser
import com.intellij.ui.jcef.JBCefBrowserBase
import com.intellij.ui.jcef.JBCefJSQuery
import com.intellij.util.ui.UIUtil
import org.cef.browser.CefBrowser
import org.cef.browser.CefFrame
import org.cef.handler.CefLoadHandlerAdapter
import java.awt.BorderLayout
import java.awt.Color
import java.awt.datatransfer.StringSelection
import java.io.File
import java.nio.charset.StandardCharsets
import javax.swing.JButton
import javax.swing.JComponent
import javax.swing.JLabel
import javax.swing.JPanel
import javax.swing.JScrollPane
import javax.swing.JTextArea
import javax.swing.JTextField
import javax.swing.SwingUtilities

class RelayStudioToolWindowFactory : ToolWindowFactory, DumbAware {

    companion object {
        val PANEL_KEY: Key<RelayStudioPanel> = Key.create("RELAY_AI_STUDIO_PANEL")
    }

    override fun createToolWindowContent(project: Project, toolWindow: ToolWindow) {
        val panel = RelayStudioPanel(project)
        project.putUserData(PANEL_KEY, panel)
        val content = ContentFactory.getInstance().createContent(panel.component, "", false)
        Disposer.register(content, panel)
        toolWindow.contentManager.addContent(content)
    }
}

class RelayStudioPanel(private val project: Project) : Disposable {

    private val gson = Gson()
    private val workspacePath = project.basePath ?: System.getProperty("user.home")
    private val backend = RelayStudioBackend(workspacePath)
    private var browser: JBCefBrowser? = null
    private var jsQuery: JBCefJSQuery? = null

    val component: JComponent

    init {
        Disposer.register(this, backend)
        component = if (JBCefApp.isSupported()) {
            createJcefPanel()
        } else {
            createSwingFallbackPanel()
        }
    }

    private fun hex(c: Color): String = String.format("#%02x%02x%02x", c.red, c.green, c.blue)

    private fun themePayload(): JsonObject {
        val bg = UIUtil.getPanelBackground()
        val isLight = (bg.red * 299 + bg.green * 587 + bg.blue * 114) / 1000 > 128
        val palette = JsonObject()
        palette.addProperty("--relay-bg", hex(bg))
        palette.addProperty("--relay-surface", hex(UIUtil.getTextFieldBackground()))
        palette.addProperty("--relay-fg", hex(UIUtil.getLabelForeground()))
        val payload = JsonObject()
        payload.addProperty("kind", "theme")
        payload.addProperty("theme", if (isLight) "light" else "dark")
        payload.add("palette", palette)
        return payload
    }

    private fun buildInlineHtml(): String {
        val uiDir = RelayStudioBackend.resolveUiDir()
        val htmlText: String
        val cssText: String
        val jsText: String
        if (File(uiDir, "index.html").isFile) {
            htmlText = File(uiDir, "index.html").readText(StandardCharsets.UTF_8)
            cssText = File(uiDir, "styles.css").readText(StandardCharsets.UTF_8)
            jsText = File(uiDir, "app.js").readText(StandardCharsets.UTF_8)
        } else {
            htmlText = javaClass.getResourceAsStream("/studio_ui/index.html")?.bufferedReader(StandardCharsets.UTF_8)?.readText()
                ?: "<html><body><h3>Relay AI Studio UI missing</h3></body></html>"
            cssText = javaClass.getResourceAsStream("/studio_ui/styles.css")?.bufferedReader(StandardCharsets.UTF_8)?.readText() ?: ""
            jsText = javaClass.getResourceAsStream("/studio_ui/app.js")?.bufferedReader(StandardCharsets.UTF_8)?.readText() ?: ""
        }
        val query = jsQuery
        val bridgeScript = if (query != null) {
            "window.__rzaIntelliJSend = function(payload) { ${query.inject("payload")} }; " +
                "window.__relayIntelliJSend = window.__rzaIntelliJSend;"
        } else {
            ""
        }
        return htmlText
            .replace("""<link rel="stylesheet" href="styles.css" />""", "<style>\n$cssText\n</style>")
            .replace("""<script src="app.js"></script>""", "<script>\n$bridgeScript\n$jsText\n</script>")
    }

    private fun sendToWebview(obj: JsonObject) {
        val b = browser ?: return
        val encoded = gson.toJson(gson.toJson(obj))
        SwingUtilities.invokeLater {
            try {
                b.cefBrowser.executeJavaScript("window.__rzaReceiveHostMessage && window.__rzaReceiveHostMessage($encoded);", "", 0)
            } catch (_: Throwable) {
            }
        }
    }

    fun prefillPrompt(text: String) {
        val msg = JsonObject()
        msg.addProperty("kind", "prefillPrompt")
        msg.addProperty("text", text)
        pushIdeContext()
        sendToWebview(msg)
    }

    fun pushIdeContext() {
        ApplicationManager.getApplication().invokeLater {
            if (project.isDisposed) return@invokeLater
            val fem = FileEditorManager.getInstance(project)
            val vfile = fem.selectedFiles.firstOrNull()
            val editor = fem.selectedTextEditor
            val selection = editor?.selectionModel?.selectedText?.take(8000)

            val ctx = JsonObject()
            ctx.addProperty("active_file", vfile?.path)
            ctx.addProperty("selection", selection?.takeIf { it.isNotEmpty() })

            val msg = JsonObject()
            msg.addProperty("kind", "ideContext")
            msg.add("context", ctx)
            sendToWebview(msg)
        }
    }

    private fun createJcefPanel(): JComponent {
        val jbBrowser = JBCefBrowser()
        browser = jbBrowser
        Disposer.register(this, jbBrowser)

        val query = JBCefJSQuery.create(jbBrowser as JBCefBrowserBase)
        jsQuery = query
        Disposer.register(this, query)

        query.addHandler { raw ->
            handleFromWebview(raw)
            null
        }

        backend.addEventListener { ev ->
            val wrapper = JsonObject()
            wrapper.addProperty("kind", "event")
            wrapper.add("event", ev)
            sendToWebview(wrapper)
        }

        jbBrowser.jbCefClient.addLoadHandler(object : CefLoadHandlerAdapter() {
            override fun onLoadEnd(browser: CefBrowser?, frame: CefFrame?, httpStatusCode: Int) {
                sendToWebview(themePayload())
                pushIdeContext()
            }
        }, jbBrowser.cefBrowser)

        val connection = project.messageBus.connect(this)
        connection.subscribe(FileEditorManagerListener.FILE_EDITOR_MANAGER, object : FileEditorManagerListener {
            override fun selectionChanged(event: FileEditorManagerEvent) {
                pushIdeContext()
            }
        })
        ApplicationManager.getApplication().messageBus.connect(this)
            .subscribe(LafManagerListener.TOPIC, LafManagerListener {
                sendToWebview(themePayload())
            })

        jbBrowser.loadHTML(buildInlineHtml(), "http://relay-ai-studio.local/index.html")

        val container = JPanel(BorderLayout())
        container.add(jbBrowser.component, BorderLayout.CENTER)
        return container
    }

    private fun handleFromWebview(raw: String) {
        val msg = try {
            JsonParser.parseString(raw).asJsonObject
        } catch (_: Throwable) {
            return
        }
        val kind = msg.get("kind")?.asString ?: return
        if (kind == "rpc") {
            val id = msg.get("id")?.asInt ?: return
            val method = msg.get("method")?.asString ?: return
            val params = msg.getAsJsonObject("params") ?: JsonObject()
            ApplicationManager.getApplication().executeOnPooledThread {
                backend.call(method, params).whenComplete { result, err ->
                    val reply = JsonObject()
                    reply.addProperty("kind", "rpcResult")
                    reply.addProperty("id", id)
                    if (err != null) {
                        val cause = err.cause ?: err
                        reply.addProperty("error", cause.message ?: cause.toString())
                    } else {
                        reply.add("result", result ?: JsonObject())
                    }
                    sendToWebview(reply)
                }
            }
        } else if (kind == "hostAction") {
            val action = msg.get("action")?.asString ?: return
            val payload = msg.getAsJsonObject("payload") ?: JsonObject()
            handleHostAction(action, payload)
        }
    }

    private fun handleHostAction(action: String, payload: JsonObject) {
        when (action) {
            "ready", "requestIdeContext" -> {
                sendToWebview(themePayload())
                pushIdeContext()
            }
            "copyText" -> {
                val text = payload.get("text")?.asString ?: return
                CopyPasteManager.getInstance().setContents(StringSelection(text))
            }
            "pickAttachment" -> {
                ApplicationManager.getApplication().invokeLater {
                    val descriptor = FileChooserDescriptor(true, true, false, false, false, true)
                    descriptor.title = "Attach File, Image, PDF, or Folder to Relay AI Studio"
                    val chosen = FileChooser.chooseFiles(descriptor, project, null)
                    for (vf in chosen) {
                        val reply = JsonObject()
                        reply.addProperty("kind", "attachedFile")
                        reply.addProperty("path", vf.path)
                        sendToWebview(reply)
                    }
                }
            }
            "openFile" -> {
                val p = payload.get("path")?.asString ?: return
                ApplicationManager.getApplication().invokeLater {
                    val vf = LocalFileSystem.getInstance().refreshAndFindFileByPath(p)
                    if (vf != null) {
                        FileEditorManager.getInstance(project).openFile(vf, true)
                    }
                }
            }
            "openDiff" -> {
                val rel = payload.get("path")?.asString ?: return
                ApplicationManager.getApplication().executeOnPooledThread {
                    val headText = readGitHeadFile(rel)
                    val targetFile = File(workspacePath, rel)
                    val currentText = if (targetFile.isFile) targetFile.readText(StandardCharsets.UTF_8) else ""
                    ApplicationManager.getApplication().invokeLater {
                        val dcf = DiffContentFactory.getInstance()
                        val left = dcf.create(project, headText)
                        val right = dcf.create(project, currentText)
                        val request = SimpleDiffRequest("Relay AI Studio Diff: $rel", left, right, "HEAD", "Working Tree")
                        DiffManager.getInstance().showDiff(project, request)
                    }
                }
            }
        }
    }

    private fun readGitHeadFile(relPath: String): String {
        return try {
            val pb = ProcessBuilder("git", "show", "HEAD:$relPath")
            pb.directory(File(workspacePath))
            val proc = pb.start()
            val out = proc.inputStream.bufferedReader(StandardCharsets.UTF_8).readText()
            proc.waitFor()
            if (proc.exitValue() == 0) out else ""
        } catch (_: Throwable) {
            ""
        }
    }

    private fun createSwingFallbackPanel(): JComponent {
        val root = JPanel(BorderLayout(6, 6))
        val status = JLabel("Relay AI Studio (Swing Fallback — JCEF unavailable)")
        val output = JTextArea()
        output.isEditable = false
        output.lineWrap = true
        val input = JTextField()
        val sendBtn = JButton("Send")
        var sessionId: String? = null

        backend.addEventListener { ev ->
            val text = ev.get("text")?.asString
            if (!text.isNullOrEmpty()) {
                SwingUtilities.invokeLater { output.append("$text\n") }
            }
        }
        backend.call("studio/initialize").whenComplete { res, err ->
            SwingUtilities.invokeLater {
                if (err != null) {
                    output.append("Backend error: ${err.message}\n")
                } else if (res != null && res.isJsonObject) {
                    sessionId = res.asJsonObject.getAsJsonObject("session")?.get("id")?.asString
                    output.append("Connected to Relay AI Studio ($workspacePath). Type /help for commands.\n")
                }
            }
        }
        sendBtn.addActionListener {
            val sid = sessionId ?: return@addActionListener
            val text = input.text.trim()
            if (text.isEmpty()) return@addActionListener
            input.text = ""
            output.append("\nYou: $text\n")
            val params = JsonObject()
            params.addProperty("session_id", sid)
            params.addProperty("text", text)
            backend.call("studio/prompt", params)
        }
        val south = JPanel(BorderLayout(4, 4))
        south.add(input, BorderLayout.CENTER)
        south.add(sendBtn, BorderLayout.EAST)
        root.add(status, BorderLayout.NORTH)
        root.add(JScrollPane(output), BorderLayout.CENTER)
        root.add(south, BorderLayout.SOUTH)
        return root
    }

    override fun dispose() {
        // backend, browser, jsQuery are registered as child Disposables
    }
}
