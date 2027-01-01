# Relay session recovery və rollback

## Task bərpası

1. Eyni canonical layihəni və əvvəlki Relay session-u açın.
2. **Agents → Execution checkpoints** bölməsində task-ı seçib planı və blocker səbəbini yoxlayın.
3. Model/effort, provider consent və budget-i təhlükəsiz checkpoint-də tənzimləyin. Lazım olarsa failed subtask-a yeni model təyin edin və **Retry subtask** seçin.
4. **Resume checkpoint** və ya `/resume <task-id>` istifadə edin. Relay tamamlanmış mərhələləri saxlayır, pending mərhələləri yenidən qiymətləndirir.

Git HEAD/index və etibarlı working tree fingerprint dəyişərsə avtomatik yazma bərpa edilmir. Gözlənilməz Git dəyişikliklərinin təsirini yoxlamaq lazım gəlir. Qəfil çöküşdə yarımçıq worker “interrupted” kimi görünə və yenidən planlanma tələb edə bilər. Checkpoint bərpası native provider thread-i yox, Relay planı, assignment və evidence-i yeni worker-ə ötürür.

## Account A → B

Hesab dəyişikliyini öz səlahiyyətli native provider login interfeysinizdə edin. Relay hesab rotasiyası etmir. Yenilənən Codex fingerprint quota və cooldown-u ayırır. Fərqli hesabın worker App Server-də hiss edilməsi input verilmədən task-ı dayandırır. Antigravity identity rəsmi structured məlumatda əlçatan deyilsə müvəqqəti quota ownership kimi təqdim edilmir. Kataloq modeliniz yeni hesabda mövcud deyilsə eyni Relay session-da uyğun pin seçin.

## Backup və rollback

`relay_release.py` release fayllarını atomik əvəz edir və əvvəl mövcud mənbə, config və runtime snapshot-ı yaradır. Legacy session-lar yerində qalır. Yeni task journal köhnə JSON checkpoint-ləri lazy şəkildə oxuyur. Backup provider auth cache-i kopyalamır. Local session məlumatları olan backup-ı məxfi saxlayın.

Backend-i əvvəlki versiyaya qaytarmaq üçün aktiv işləri dayandırın, göstərilən backup qovluğunu seçin və aşağıdakı əmri lokal Python ilə icra edin.

```powershell
$python = Get-Content -Encoding UTF8 "$env:LOCALAPPDATA\RzaAI\python-path.txt"
& $python -B "$HOME\RzaAI-Setup\relay-next\relay_release.py" restore "$env:LOCALAPPDATA\RzaAI" "<release-backup-path>"
```

Sonra əvvəlki VSIX və IntelliJ ZIP-i `%LOCALAPPDATA%\RzaAI\dist`-dən quraşdırın və IDE pəncərələrini yeniləyin. Script source checksum-larını yoxlayır və yeni runtime/session fayllarını qoruyur. Config və runtime snapshot-ı tam geri qaytarmaq ayrıca manual recovery-dir. Bu əməliyyat sonradan yaranmış tarixi itirə biləcəyi üçün standart rollback runtime-a toxunmur.
