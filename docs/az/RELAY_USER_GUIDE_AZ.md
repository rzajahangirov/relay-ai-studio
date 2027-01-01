# Relay AI Studio 1.5.0 istifadə bələdçisi

VS Code və Antigravity IDE-də Activity Bar-dan **Relay AI Studio** açın. IntelliJ IDEA-da sağ **Relay AI Studio** Tool Window-dan istifadə edin. Yeniləmə quraşdırıldıqdan sonra açıq VS Code/Antigravity pəncərəsində **Reload Window** seçin, IntelliJ IDEA-nı isə növbəti dəfə yenidən başladın.

- **Standard** mövcud Model, Effort, Access, Attach, Editor, Usage və Review axınlarını default olaraq qoruyur.
- **Supervisor** ayrıca Model, Effort, Economy/Balanced/Quality profili və müstəqil fayl sahibləri üçün **detached Git worktree** paralel yazma dəstəyi verir. Plan, subtask-lar, worktree statusu və evidence **Agents** bölməsində görünür.
- **Accounts (Settings):** Codex üçün təsdiqlənmiş profil və yoxlama vaxtını göstərir; Antigravity CLI 1.6.6 sabit account ID vermədiyi üçün uydurma profil əvəzinə real vəziyyəti göstərir. **Refresh Accounts** mövcud provider metadata-sını yeniləyir.
- **Memory (Settings):** **Project** və **Global** scope-ları ayrı idarə olunur. Qeyd əlavə etmə, redaktə, silmə, təsdiqli təmizləmə, deduplication, conflict və source-hash ilə outdated aşkarlanması mövcuddur. Gizli açar/məlumatlar avtomatik bloklanır və hər prompt-a maksimum 4 uyğun cari qeyd daxil edilir.
- **Performance Analytics (Settings):** Opt-in lokal statistika — ölçülmüş verified completion faizi, orta icra müddəti, test nəticələri, düzəlişlər və operator feedback-i (`helpful`/`needs-work`). Reset düyməsi təsdiqlə işləyir və chat/task tarixçəsinə toxunmur.
- **CLI və Task-ID bərpası (`ai-work` köhnə alias kimi də qorunur):**
  - `relay-ai supervisor --session-id <id> "<task>"` — mövcud Supervisor sessiyasında terminaldan tapşırıq başladır.
  - `relay-ai resume --task-id <id>` — həm Standard, həm də Supervisor checkpoint-lərini task ID ilə təhlükəsiz bərpa edir.
  - `relay-ai acp` — JetBrains ACP client-ləri üçün standart protokol giriş nöqtəsidir.
- **Review & Safety:** Dəyişiklik revision yoxlaması, təsdiqli **Revert** / **Revert Hunk**, staged/index qoruması, Full Access üçün sessiya-daxili təsdiq və sandbox escalation bloklanması qüvvədədir.

Rollback və bərpa təlimatları üçün `RELAY_SESSION_RECOVERY_AZ.md` və `RELAY_1.5.0_RELEASE_NOTES_AZ.md` fayllarına baxın.
