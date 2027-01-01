# Relay AI Studio 1.4.0 implementation status

Bu mərhələli buraxılışdır. 2.0.0 tamamlandı kimi təqdim edilmir. Persistent engineering checklist `IMPLEMENTATION_CHECKLIST.md` faylındadır.

**Lokal quraşdırma.** Backend, VS Code, Antigravity IDE və IntelliJ IDEA 1.4.0 olaraq təsdiqlənib. Quraşdırılmış VSIX/ZIP və üç IDE-dəki ortaq UI faylları build mənbəyi ilə bayt-bayt yoxlanılıb. Launcher və extension ID-ləri qorunub. Açıq IDE prosesləri bağlanmayıb.

**Yoxlama.** 64 Python testi, Node UI testi və Chromium-da 320, 346, 400 və 720 px light/dark panel sınaqları keçib. Mock qərarlar, parallel batch, budget, checkpoint recovery, A/B quota, Git revision guard, draft conflict və backup/rollback əhatə olunub. Canlı AI çağırışı edilməyib. Quraşdırma CLI-ləri Crashpad və deprecation warning-ləri yazsa da, hər iki extension registry 1.4.0 göstərib.

**Backup.** `%USERPROFILE%\RzaAI-Setup\backups\relay-1.3.0-before-1.4.0` qovluğunda əvvəlki backend mənbəyi, `config.json` və runtime snapshot-u saxlanıb. Source rollback ayrıca fixture-də yoxlanıb. Backup qorunan session mətnini əhatə edə bilər.

| Funksiya | Status | Qeyd |
| --- | --- | --- |
| Standard və Supervisor selection, session defaults | IMPLEMENTED | Legacy Standard tier və model pin-ləri qorunur. |
| LLM qərar pipeline, model seçimi, DAG və bounded repair | IMPLEMENTED | Mock qərarlar mövcud adapter wiring-i və backend scheduler ilə yoxlanır. |
| Paralel readonly worker, serialized writes | IMPLEMENTED | Overlap aşkarlanır. Eyni workspace-də paralel yazma başlamır. |
| Write isolation / transactional patch integration | PARTIALLY IMPLEMENTED | File ownership Git snapshot üzərindən post-check edilir. Worktree və avtomatik rollback yoxdur. |
| Bounded corrections, replanning, pause/stop/cancel və verification | IMPLEMENTED | Plan/evidence və budget checkpoint-də qalır. Native model correctness smoke icra edilməyib. |
| Session/task checkpoints, revision və task-ID resume | IMPLEMENTED | CLI Standard və Studio/ACP supervisor yolları ayrıdır. |
| Native provider thread continuation | NOT IMPLEMENTED | Ephemeral native turn-lər, Relay handoff. |
| Codex account-aware cache və cooldown | IMPLEMENTED | Native identity-dən opaque fingerprint. Mock A/B isolation. |
| Antigravity identity və provider account picker | PARTIALLY IMPLEMENTED | Structured ID yoxdur, unknown usage gizlədilir, native login manualdır. |
| Project memory və adaptive performance | PARTIALLY IMPLEMENTED | Opt-in notes, verified manifest və model counters. Real usage attribution və human feedback scoring yoxdur. |
| Draft / follow-up / pending attachment saxlanması | IMPLEMENTED | Debounced persist, revision və protected text guard. Attachment GC yoxdur. |
| Destructive UI confirmations və Git diff revision | IMPLEMENTED | Delete lokal Trash, staged/index guard və Review marker revision. Trash restore UI yoxdur. |
| Standard CLI, ACP və IDE artifacts | IMPLEMENTED | CLI Supervisor resume birbaşa terminalda açılmır. ACP və Studio-da mövcuddur. |
| Native IDE və canlı provider end-to-end | UNVERIFIED | Model quota istifadə olunmadı. Görünüş və RPC mock ilə yoxlandı. |

Əsas dəyişən fayllar `orchestrator.py`, `providers.py`, `live_workers.py`, `studio_core.py`, `acp_server.py`, yeni `supervisor.py` və `relay_state.py`, `studio_ui/{app.js,index.html,styles.css}`, VS Code build və test fixture-ləri, IntelliJ manifest/builder və editor context bridge, `test_supervisor.py`, `relay_release.py`.
