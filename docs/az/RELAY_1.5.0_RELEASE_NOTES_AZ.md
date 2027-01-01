# Relay AI Studio 1.5.0 — Release Notes və Quraşdırma Planı

## Yeniliklər (1.4.0 → 1.5.0)
- **Paralel izolyasiya olunmuş yazma (`relay_worktree.py`):** Müstəqil fayl sahibləri üçün detached Git worktree-lərdə paralel icra, overlap serializasiyası, compare-before-write inteqrasiya, çoxfayllı atomik rollback, xarici redaktə/staged/untracked qoruması və idempotent bərpa.
- **Global və Project Memory (`relay_state.py`):** İki ayrı scope, deduplication, conflict və source-hash outdated aşkarlanması, secret bloklanması, edit/remove/clear və məhdud (≤4) kontekst enjeksiyası.
- **Performance Analytics və Statistik Adaptive Routing:** Real test nəticələri, müddət, düzəlişlər, operator feedback-i və minimum 5 keyfiyyət nümunəsi əsasında Supervisor prompt-una real müşahidələrin ötürülməsi.
- **Account-aware Codex bərpası (`live_workers.py`):** Eyni təsdiqlənmiş hesabda read-only `thread/resume`, fərqli hesabda və ya mid-turn hesab dəyişikliyində təhlükəsiz dayandırma, əks halda portable recovery.
- **Supervisor CLI və Task-ID bərpası (`relay_cli.py`, `orchestrator.py`):** `ai-work supervisor --session-id <id>` və `ai-work resume --task-id <id>`.
- **Settings UI (Accounts, Memory, Performance Analytics):** Bütün üç IDE-də (VS Code, Antigravity IDE, IntelliJ IDEA) ortaq responsiv UI.
- **Təhlükəsizlik düzəlişi:** `live_workers.py` daxilində Full Access və isolated worktree no-escalation mesaj və siyasət ayrılığı düzəldildi.

## Paket yerləri (təsdiqlənib, hələ quraşdırılmayıb)
- **Staged Backend & UI:** `%USERPROFILE%\RelayAIStudio-Setup\relay-next-1.5\`
- **VS Code / Antigravity VSIX:** `%USERPROFILE%\RelayAIStudio-Setup\vscode-extension\rza-ai-studio-1.5.0.vsix`
- **IntelliJ Plugin ZIP:** `%USERPROFILE%\RelayAIStudio-Setup\intellij-plugin\dist\rza-ai-studio-intellij-1.5.0.zip`

## Təsdiqdən sonra quraşdırma əmrləri
```powershell
$py = (Get-Content -Encoding UTF8 "$env:LOCALAPPDATA\RzaAI\python-path.txt").Trim()
& $py -B "%USERPROFILE%\RelayAIStudio-Setup\relay-next-1.5\relay_release.py" install "$env:LOCALAPPDATA\RzaAI" "%USERPROFILE%\RelayAIStudio-Setup\backups\relay-1.4.0-before-1.5.0"
Copy-Item "%USERPROFILE%\RelayAIStudio-Setup\vscode-extension\rza-ai-studio-1.5.0.vsix" "$env:LOCALAPPDATA\RzaAI\dist\" -Force
Copy-Item "%USERPROFILE%\RelayAIStudio-Setup\intellij-plugin\dist\rza-ai-studio-intellij-1.5.0.zip" "$env:LOCALAPPDATA\RzaAI\dist\" -Force
& "$env:LOCALAPPDATA\Programs\Antigravity IDE\bin\antigravity-ide.cmd" --install-extension "%USERPROFILE%\RelayAIStudio-Setup\vscode-extension\rza-ai-studio-1.5.0.vsix" --force
& "$env:LOCALAPPDATA\Programs\Microsoft VS Code\bin\code.cmd" --install-extension "%USERPROFILE%\RelayAIStudio-Setup\vscode-extension\rza-ai-studio-1.5.0.vsix" --force
$env:RELAY_STUDIO_UI_DIR = "%USERPROFILE%\RelayAIStudio-Setup\relay-next-1.5\studio_ui"
& $py "%USERPROFILE%\RelayAIStudio-Setup\intellij-plugin\build_intellij_plugin.py" --install
```

## Rollback
```powershell
$py = (Get-Content -Encoding UTF8 "$env:LOCALAPPDATA\RzaAI\python-path.txt").Trim()
& $py -B "%USERPROFILE%\RelayAIStudio-Setup\relay-next-1.5\relay_release.py" restore "$env:LOCALAPPDATA\RzaAI" "%USERPROFILE%\RelayAIStudio-Setup\backups\relay-1.4.0-before-1.5.0"
```
