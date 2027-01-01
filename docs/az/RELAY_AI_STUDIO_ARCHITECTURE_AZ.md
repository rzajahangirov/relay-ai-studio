# Relay AI Studio 1.4.0 arxitekturası

```mermaid
flowchart LR
  IDE["VS Code / Antigravity / IntelliJ"] --> UI["Ortaq Studio paneli"]
  UI --> RPC["Studio JSON-RPC"]
  ACP["ACP client"] --> Engine["StudioEngine"]
  RPC --> Engine
  CLI["ai-work"] --> Standard["Standard Scheduler"]
  Engine --> Standard
  Engine --> Sup["Relay Supervisor"]
  Sup --> Guard["DAG, model, permission və budget yoxlaması"]
  Guard --> Child["OwnedProcess"]
  Standard --> Child
  Child --> Codex["Codex App Server / exec"]
  Child --> Agy["Antigravity CLI"]
  Standard --> Store["TaskJournal / Git fingerprint"]
  Sup --> Store
  Sup --> Memory["Project memory və statistikalar"]
```

Standard legacy tier, Auto Routing, manual pin, effort və permission sistemini saxlayır. Mövcud session mode field-i olmadıqda Standard seçilir. Supervisor ayrıca model pin, effort, profile və budget ilə çalışır. Class `Supervisor` statik stage siyahısı seçmir. Plan və sonrakı qərarlar mövcud provider adapteri ilə çağırılan modelin versiyalı JSON çıxışından alınır.

- **Qərar sərhədi.** `supervisor.py` schema, size limits, model pins, capabilities, repo paths, dependencies, consent və invocation budgets yoxlayır. Yalnız read-only işlər paralel işləyir. Yazma işləri project lock altında tək-tək icra olunur. Declare edilməmiş fayl dəyişiklikləri sonradan aşkarlanır və checkpoint dayanır. Bu buraxılış worktree izolyasiyası və rollback patch generation təqdim etmir.
- **İcra sübutu.** Native Codex command completion event-i allowlisted test pattern və exit code ilə etiketlənir. File ownership, Git HEAD/index və working tree fingerprint faktiki lokal yoxlamadır. Supervisor modelinin mətn iddiası test sübutu sayılmır.
- **Provider sərhədi.** Codex və Antigravity adapterləri hazırkı subscription və sandbox-dan istifadə edir. Antigravity terminal tələb edən subtask üçün uyğun deyil. Full Access yalnız təsdiqlənmiş Codex workspace sandbox-ıdır.
- **Persist.** `runtime/projects/<project>/sessions/<session>/tasks/<id>.json` canonical task journal-dır. `task.json` cari uyğunluq və status snapshot-ıdır. Session revision lock-u `runtime/studio/sessions` JSON-larını qoruyur. Köhnə fayllar yerində oxunur.
- **Məlumat.** Məhdud conversation excerpts, file references, dependency summaries və opt-in local memory. Başqa provider-ə keçiddə orijinal provider-ə məxsus draft/handoff konteksti, IDE mətni və attachment-in xam məzmunu göndərilmir. Provider-native thread recovery tətbiq edilmir.
- **Account.** Codex üçün native account metadata-dan lokal duzlu opaque fingerprint, ayrıca cache və cooldown. Antigravity 1.6.6 üçün etibarlı structured identifier aşkarlanmadı. Təzə availability yoxlanır və account-bound usage cari kimi təqdim edilmir. Auto account switching yoxdur.

Backend `orchestrator.py`, `studio_core.py`, `supervisor.py`, `relay_state.py`, `providers.py`, `live_workers.py` və `acp_server.py` fayllarından, ortaq panel `studio_ui` və IDE körpülərindən ibarətdir.
