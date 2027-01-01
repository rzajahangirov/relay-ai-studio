# Relay AI Studio 1.5.0 — Release Notes və Quraşdırma Planı

## Yeniliklər (1.4.0 → 1.5.0)
- **Paralel izolyasiya olunmuş yazma (`relay_worktree.py`):** Müstəqil fayl sahibləri üçün detached Git worktree-lərdə paralel icra, overlap serializasiyası, compare-before-write inteqrasiya, çoxfayllı atomik rollback, xarici redaktə/staged/untracked qoruması və idempotent bərpa.
- **Global və Project Memory (`relay_state.py`):** İki ayrı scope, deduplication, conflict və source-hash outdated aşkarlanması, secret bloklanması, edit/remove/clear və məhdud (≤4) kontekst enjeksiyası.
- **Performance Analytics və Statistik Adaptive Routing:** Real test nəticələri, müddət, düzəlişlər, operator feedback-i və minimum 5 keyfiyyət nümunəsi əsasında Supervisor prompt-una real müşahidələrin ötürülməsi.
- **Account-aware Codex bərpası (`live_workers.py`):** Eyni təsdiqlənmiş hesabda read-only `thread/resume`, fərqli hesabda və ya mid-turn hesab dəyişikliyində təhlükəsiz dayandırma, əks halda portable recovery.
- **Supervisor CLI və Task-ID bərpası (`relay_cli.py`, `orchestrator.py`):** `relay-ai supervisor --session-id <id>` və `relay-ai resume --task-id <id>` (`ai-work` alias-ı qorunur).
- **Settings UI (Accounts, Memory, Performance Analytics):** Bütün üç IDE-də (VS Code, Antigravity IDE, IntelliJ IDEA) ortaq responsiv UI.
- **Təhlükəsizlik düzəlişi:** `live_workers.py` daxilində Full Access və isolated worktree no-escalation mesaj və siyasət ayrılığı düzəldildi.

## Paket yerləri (lokal build çıxışları)
- **Backend paketi:** `src/relay_ai_studio/`
- **VS Code / Antigravity VSIX:** `extensions/vscode/relay-ai-studio-1.5.0-dev.vsix`
- **IntelliJ Plugin ZIP:** `extensions/intellij/dist/relay-ai-studio-intellij-1.5.0-dev.zip`

## Təsdiqdən sonra quraşdırma əmrləri
```powershell
.\scripts\Install-RelayAI.ps1 -AddUserPath -InstallAgyAgents -MigrateLegacy -RegisterJetBrainsAcp
& "$env:LOCALAPPDATA\Programs\Antigravity IDE\bin\antigravity-ide.cmd" --install-extension ".\extensions\vscode\relay-ai-studio-1.5.0-dev.vsix" --force
& "$env:LOCALAPPDATA\Programs\Microsoft VS Code\bin\code.cmd" --install-extension ".\extensions\vscode\relay-ai-studio-1.5.0-dev.vsix" --force
```

## Rollback (`relay_release.py`)
```powershell
$py = (Get-Content -Encoding UTF8 "$env:LOCALAPPDATA\RelayAIStudio\python-path.txt").Trim()
& $py -B -m relay_ai_studio.relay_release restore "$env:LOCALAPPDATA\RelayAIStudio" "<BACKUP_DIR>"
```
