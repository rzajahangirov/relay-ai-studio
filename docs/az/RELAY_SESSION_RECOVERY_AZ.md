# Relay session recovery və rollback (1.5.0)

## Task-ID və Native/Portable bərpa

1. Eyni layihədə əvvəlki Relay session-u açın və ya terminaldan `relay-ai resume --task-id <task-id>` (`ai-work` alias-ı da işləyir) icra edin.
2. **Codex native read-only resume:** Sessiyada `native_resume` aktivdirsə və Codex hesabının təsdiqlənmiş opaque fingerprint-i, model pin-i və iş qovluğu dəyişməyibsə, read-only mərhələlərdə `thread/resume` istifadə olunur. Thread mövcud deyilsə avtomatik portable kontekstə keçir.
3. **Hesab dəyişikliyi qoruması:** Codex hesabı dəyişərsə (pre-turn və ya mid-turn `account/updated`), əvvəlki native thread ID-si və layihə prompt-u yeni hesaba göndərilmir — iş təhlükəsiz dayandırılır və keş etibarsızlaşdırılır.
4. **Antigravity portable recovery:** Quraşdırılmış `agy 1.6.6` CLI maşın-oxunan sabit account ID təqdim etmədiyi üçün Antigravity sessiyaları hər zaman yığcam, icazəli Relay portable kontekst paketi ilə bərpa olunur.
5. **Yarımçıq worktree bərpası:** Qismən tətbiq olunmuş izolyasiya patçları (`integrating` statusu) idempotent yoxlama ilə təhlükəsiz tamamlanır; əsas workspace kənardan dəyişibsə inteqrasiya təkrarlanmır.

## Backup və Rollback (1.5.0 → 1.4.0)

`relay_release.py` aktiv `task.lock` yoxlaması edir, əvvəlki 1.4.0 mənbəyini, `config.json`-u və runtime snapshot-ını backup qovluğuna köçürür və bütün faylları SHA-256 ilə yoxlayır.

Geri qaytarmaq üçün aktiv işləri dayandırıb icra edin:

```powershell
$python = (Get-Content -Encoding UTF8 "$env:LOCALAPPDATA\RelayAIStudio\python-path.txt").Trim()
& $python -B -m relay_ai_studio.relay_release restore "$env:LOCALAPPDATA\RelayAIStudio" "<BACKUP_DIR>"
```

IDE paketlərini 1.4.0-a qaytarmaq üçün:
- Antigravity IDE / VS Code: `relay-ai-studio-1.4.0.vsix` paketini `--install-extension ... --force` ilə yenidən quraşdırın.
- IntelliJ IDEA: `relay-ai-studio-intellij-1.4.0.zip` arxivini quraşdırın.

Standart rollback istifadəçi sessiyalarına, yaddaşa, attachment-lərə və sonradan yaranan checkpoint-lərə toxunmur.
