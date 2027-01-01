# Relay AI Studio 1.5.0 — Requirements Matrix və Status

**Status:** Relay AI Studio **1.5.0** funksionallığı `main` branch-ına inteqrasiya olunub, paketlənib və tam test olunub. Mövcud quraşdırılmış **1.4.0** canlı versiyası istifadəçi təsdiqinə qədər dəyişdirilməyib.

**Avtomatik yoxlama nəticələri (0 Codex çağırışı, 0 lazımsız canlı AI çağırışı):**
- **85 / 85 Python unit və inteqrasiya testi KEÇDİ** (mövcud reqressiya + `migration.py` + Windows path validation + 18 yeni 1.5.0 worktree, memory, analytics, CLI, native resume, sandbox və release backup/rollback testi).
- **Node UI testi (`test_studio_ui.js`) KEÇDİ.**
- **Chromium responsiv UI testləri (320px dark, 346px light, 400px dark, 720px light) KEÇDİ.**
- **Paket və SHA-256 uyğunluq yoxlaması KEÇDİ:** `studio_core.py`, `relay-ai-studio-*.vsix` və `relay-ai-studio-intellij-*.zip` daxilində ortaq `studio_ui/{index.html,styles.css,app.js}` faylları bayt-bayt eynidir.

---

## Requirements Matrix (1.5.0)

| Kateqoriya / Funksiya | Status | Təsdiqlənmiş detal və ya məhdudiyyət |
| --- | --- | --- |
| Standard və Supervisor rejim seçimi, session default-ları | IMPLEMENTED & VERIFIED | Legacy Standard tier, model pin və session uyğunluğu tam qorunur. |
| Supervisor LLM qərar pipeline, DAG, bounded repair/replan | IMPLEMENTED & VERIFIED | Strict schema, path/capability yoxlaması, budget limitləri və bounded repair test olunub. |
| Paralel müstəqil read-only və isolated write worker-lər | IMPLEMENTED & VERIFIED | `relay_worktree.py` detached Git worktree-lərdə eyni vaxtda fərqli fayllara yazmanı dəstəkləyir. |
| File ownership, overlap serializasiyası və conflict detection | IMPLEMENTED & VERIFIED | Eyni fayla sahib write subtask-lar avtomatik serial icra olunur (`serialized_with`); undeclared edit/deletion bloklanır. |
| Atomic compare-before-write inteqrasiya və rollback | IMPLEMENTED & VERIFIED | Çoxfayllı inteqrasiya xətasında əvvəl yazılan fayllar atomik geri qaytarılır; xarici user redaktələri və untracked/staged fayllar qorunur. |
| Staged baseline / submodules / custom rules fallback | IMPLEMENTED & VERIFIED | Worktree yaradılması təhlükəsiz deyilsə `IsolationUnavailable` ilə ardıcıl workspace fallback işləyir, Git index toxunulmaz qalır. |
| Global və Project Memory ayrılığı | IMPLEMENTED & VERIFIED | İki ayrı scope (`global` və `project`), deduplication, conflict aşkarlanması, source-hash ilə stale/outdated aşkarlanması, edit/delete/clear, secret bloklanması və maks. 4 uyğun qeydlə məhdud enjeksiya. |
| Performance Analytics və statistik adaptive routing | IMPLEMENTED & VERIFIED | Ölçülmüş nəticələr, test exit-code-ları, müddət, correction sayı, operator feedback (`helpful`/`needs-work`), recency çəkisi və min. 5 keyfiyyət nümunəsi ilə Supervisor prompt-una real hints ötürülür. |
| Account-aware Codex idarəetməsi və native read-only resume | IMPLEMENTED & VERIFIED | Opaque account fingerprint üzrə quota/cooldown ayrılığı, eyni təsdiqlənmiş hesabda `thread/resume`, hesab dəyişdikdə mid-turn və pre-turn dayandırma, əks halda portable recovery. |
| Antigravity account identifikasiyası | BLOCKED (External CLI limit) | Quraşdırılmış `agy 1.6.6` CLI `login --status` çıxışında maşın-oxunan sabit account ID vermir; saxta ID uydurulmur, təhlükəsiz portable recovery saxlanılır. |
| Supervisor CLI və `--task-id` ilə bərpa | IMPLEMENTED & VERIFIED | `relay-ai supervisor --session-id <id> <task>` və `relay-ai resume --task-id <id>` `relay_cli.py` vasitəsilə eyni Studio engine və approval axınına qoşulur. |
| Sandbox, approval və Full Access təhlükəsizlik siyasətləri | IMPLEMENTED & VERIFIED | `live_workers.py` Full Access və isolated worktree no-escalation yoxlaması, escalation rəddi, cwd təsdiqi, read-only və secret qoruması tam təsdiqlənib. |
| Qrafik interfeys (VS Code, Antigravity IDE, IntelliJ IDEA) | IMPLEMENTED & VERIFIED | Accounts, Global/Project Memory, Performance Analytics, Supervisor/Agents, Usage, Review, Chat, Attachments, 19 slash əmri; 320/346/400/720px light/dark testləri keçib. |
| Backup və checksum-verified rollback (`relay_release.py`) | IMPLEMENTED & VERIFIED | `relay_worktree.py` və `relay_cli.py` daxil olmaqla tam fayl siyahısı, active `task.lock` qoruması və checksum tamper aşkarlanması fixture-də test edilib. |
| Canlı IDE və canlı provider end-to-end smoke | PENDING USER APPROVAL | Bu mərhələdə Codex və canlı AI çağırışı edilməyib; istifadəçi təsdiqindən sonra yalnız tələb olunan bounded smoke icra oluna bilər. |

---

## Bounded Live Verification Plan (İstifadəçi təsdiqindən sonra)

1. **Quraşdırma və lokal IDE smoke (0 AI token):**
   - `relay_release.py install` və ya `Install-RelayAI.ps1 -MigrateLegacy` ilə 1.4.0 backup-ı yaratmaq və 1.5.0 backend-ini yerləşdirmək.
   - `relay-ai-studio-1.5.0-dev.vsix` (Antigravity IDE və VS Code) və `relay-ai-studio-intellij-1.5.0-dev.zip` (IntelliJ IDEA) paketlərini quraşdırmaq.
   - `relay-ai status`, `relay-ai acp` handshake və IDE panel açılışını (Accounts, Memory, Analytics, Review, Usage) yoxlamaq.
2. **İstəyə bağlı canlı provider smoke (yalnız əlavə təsdiqlə):**
   - Müvəqqəti Git reposunda 1 ədəd Antigravity `gemini-helium-low` read-only və ya tək fayl redaktəsi (minimal token, Codex çağırılmadan).
