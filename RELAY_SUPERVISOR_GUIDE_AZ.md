# Relay Supervisor guide

1. Chat composer-də **Supervisor** seçin.
2. **Supervisor Model** və **Supervisor Effort** ilə native katalog modelini seçin. Standard model seçiminiz ayrıca qalır.
3. **Economy**, **Balanced** və ya **Quality** seçin. Default Balanced modelə az xərc və yoxlama arasında tarazlıq tapşırır. Economy model çağırışlarını və effort-u azaltmağa, Quality imkan olduqda ayrıca review və faktiki testə üstünlük verir.
4. Access mode seçin, task-ı yazın və göndərin. Göndərilən plan və progress Chat və **Agents** panelində görünür.
5. **Settings → Supervisor and provider consent** bölməsində cross-provider scope, session budgets və yeni chat default-larını dəyişin. Razılıq həmin sessiya üçün tələb olunur.

Supervisor əvvəlcə read-only araşdırır və model qərarına uyğun minimal subtask-lar yaradır. İcra edərkən davamlı model prosesini açıq saxlamır. Fərqli mərhələlərdə qərar, review, düzəliş və replan üçün ayrıca çağırış edilir. Etibarsız qərara yalnız bir bounded repair cəhdi var. Bloklanmış və ya natamam iş checkpoint-də qalır.

| Büdcə | Default |
| --- | --- |
| Ümumi model çağırışı | 6 |
| Supervisor çağırışı | 3 |
| Worker çağırışı | 4 |
| Paralel read-only worker | 2 |
| Düzəliş və replan | Hər birinə 1 |
| Worker / ümumi timeout | 240 / 900 saniyə |
| Əlavə weekly reserve | 0%, Standard config reserve-i yenə tətbiq olunur |

Worker sayı plan, retry və correction ilə büdcədən çıxılır. Profil sabit model reytinqi yaratmır. Supervisor real model/effort variantlarını, freshness, reset, reserve və yerli statistik müşahidələri alır. Worker çatdıqda yeni plan yalnız qalan budget daxilində qəbul edilir.

**Agents** bölməsində plan, queued/active/completed/failed subtask, provider, model, effort, dependencies, duration, permission və müşahidə olunan evidence görünür. **Pause at safe point** hazırkı batch-i təhlükəsiz bitirib gözləyir. **Stop agent** yalnız seçilən worker-ə, **Cancel Task** bütün task-a aiddir. **Resume checkpoint**, **Retry subtask**, **Reassign model** checkpoint-in icra edilmədiyi halda işləyir. Aktiv Chat **Steer** mətni növbəti Supervisor qərarına əlavə edir.

**Verified** mövcud test evidence-i və qəbul meyarlarının model tərəfindən qiymətləndirilməsi deməkdir. Modelin öz cavabından saxta test statusu yaradılmır. Tamamlansa da uyğun real test evidence-i olmayan task **completed_unverified** qala bilər.

**Project memory and model observations** default söndürülüdür. Project note yaza, redaktə edə, persistent işarələyə, silə və təmizləyə bilərsiniz. Yandırıldıqda mövcud manifest kimi konkret lokal müşahidələr saxlanır. Local model statistics ayrıca opt-in-dir və minimum 5 müşahidədən sonra recency ilə çəkiləndirilmiş prior evidence verir. Statistics reset chat və task tarixçəsini silmir.
