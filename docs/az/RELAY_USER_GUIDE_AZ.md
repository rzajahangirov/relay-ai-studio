# Relay AI Studio 1.4.0 istifadə guide-ı

VS Code və Antigravity-də Activity Bar-dan **Relay AI Studio** açın. IntelliJ IDEA-da sağ Tool Window-u istifadə edin. Yeniləmədən əvvəl açıq qalmış VS Code/Antigravity pəncərəsində **Reload Window** seçin. IntelliJ artıq açıqdırsa növbəti start-da plugin versiyasını yoxlayın.

- **Standard** əvvəlki Model, Effort, Access, Attach, Editor, Usage və Review imkanları ilə default-dur.
- **Supervisor** ayrıca Model, Effort və Economy/Balanced/Quality seçimi verir. Qərar, plan, subtask və yoxlamalar **Agents** bölməsində görünür.
- **Usage** provider-in cache və availability vəziyyətini göstərir. Identifikasiyası təsdiqlənməmiş Antigravity usage fərqli hesabın cari rəqəmi kimi göstərilmir.
- **Settings** default execution mode və Supervisor pin, session-level provider consent, limitlər, memory və statistics konfiqurasiyasını təqdim edir.
- **Editor**, `@active-file` və `@selection` uyğun IDE kontekstini əlavə edir. IntelliJ selection boşaldıqda əvvəlki dəyər təmizlənir. Prompt draft, follow-up mətni və sessiyaya məxsus pending attachment reference-i lokal saxlanır. Yaddaşa yazılmamış son millisanilər və tanınan məxfi mətn saxlanmaya bilər.
- **Review** dəyişikliyin revision-unu yoxlayır. **Revert** və **Revert Hunk** təsdiq istəyir. Yeni Git dəyişiklikləri revision-u dəyişdikdə əməliyyat Preview refresh tələb edir. **Accept** həmin snapshot-a aiddir.
- **Delete** təsdiqdən sonra session JSON-u lokal Trash qovluğuna köçürür. Attachment faylları avtomatik silinmir. Trash-dən UI restore bu buraxılışda yoxdur.

`ai-work` Standard CLI-ni saxlayır. `ai-work resume --task-id <id>` Standard checkpoint seçir. Supervisor bərpası Studio **Agents** və ya ACP `/resume <id>` vasitəsilə mümkündür. `ai-work acp` client-i execution mode və Supervisor model/effort seçimlərini təqdim edir. IDE panelindən istifadə etmədən native provider thread-i bərpa edilmir.

Paketlər `dist` qovluğundadır. Mövcud extension və plugin ID-ləri qorunub. Quraşdırılmış backend lokaldır və yeni subscription tələb etmir. Rollback üçün recovery guide-a baxın.
