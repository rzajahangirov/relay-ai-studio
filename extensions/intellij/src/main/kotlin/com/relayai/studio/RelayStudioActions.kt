package com.relayai.studio

import com.intellij.openapi.actionSystem.AnAction
import com.intellij.openapi.actionSystem.AnActionEvent
import com.intellij.openapi.project.DumbAware
import com.intellij.openapi.wm.ToolWindowManager

class AskSelectionAction : AnAction(), DumbAware {
    override fun actionPerformed(e: AnActionEvent) {
        val project = e.project ?: return
        val tw = ToolWindowManager.getInstance(project).getToolWindow("Relay AI Studio") ?: return
        tw.activate {
            project.getUserData(RelayStudioToolWindowFactory.PANEL_KEY)
                ?.prefillPrompt("Explain and review @selection in @active-file")
        }
    }
}

class ReviewFileAction : AnAction(), DumbAware {
    override fun actionPerformed(e: AnActionEvent) {
        val project = e.project ?: return
        val tw = ToolWindowManager.getInstance(project).getToolWindow("Relay AI Studio") ?: return
        tw.activate {
            project.getUserData(RelayStudioToolWindowFactory.PANEL_KEY)
                ?.prefillPrompt("/review @active-file")
        }
    }
}
