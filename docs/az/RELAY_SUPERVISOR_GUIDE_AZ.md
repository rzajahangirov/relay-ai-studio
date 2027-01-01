# Relay Supervisor bələdçisi (1.5.0)

1. Chat composer-də **Supervisor** seçin.
2. **Supervisor Model**, **Supervisor Effort** və **Economy / Balanced / Quality** profilini təyin edin.
3. **Settings → Supervisor and provider consent** bölməsində cross-provider icazəsini, sessiya büdcələrini və read-only Codex **Native Resume** seçimini tənzimləyin.

## Paralel worktree izolyasiyası

- Müstəqil `file_ownership` siyahısına malik yazma subtask-ları `relay_worktree.py` vasitəsilə ayrı **detached Git worktree**-lərdə paralel icra olunur.
- Eyni fayla toxunan subtask-lar (`overlapping file_ownership`) avtomatik serializasiya olunur (`serialized_with`) — heç vaxt eyni anda çalışdırılmır.
- İnteqrasiya **compare-before-write** prinsipi ilə aparılır: əsas iş sahəsində istifadəçinin paralel redaktəsi, staged dəyişiklik və ya fayl silinməsi aşkarlanarsa inteqrasiya dayanır, əsas fayllar qorunur (çoxfayllı qismən uğursuzluqda atomik rollback edilir) və izolyasiya olunmuş worktree yoxlama üçün saxlanılır.
- Staged baseline, submodules, custom absolute deny qaydaları və ya Git filter-ləri olduqda Relay avtomatik və təhlükəsiz şəkildə ardıcıl (sequential) əsas workspace rejiminə düşür.

## Memory və Statistik Adaptive Routing

- **Global Memory** yalnız açıq user `preference`, `convention` və `note` qeydlərini qəbul edir (layihə fayl yolları bloklanır). **Project Memory** layihəyə bağlı mənbə hash-i (`source_hash`) saxlayır; mənbə fayl dəyişdikdə qeyd `outdated`, eyni mövzuda zidd qeydlər olduqda `conflict` işarələnir və prompt-a daxil edilmir.
- **Performance Analytics** yalnız real ölçülmüş nəticələri toplayır (quota/timeout kimi infrastruktur xətaları keyfiyyət faizindən ayrı saxlanılır). Minimum 5 keyfiyyət nümunəsi toplandıqdan sonra recency-weighted statistik müşahidələr Supervisor qərar prompt-una ötürülür; kifayət qədər nümunə olmayan modellər `cold-start` kimi qalır.
