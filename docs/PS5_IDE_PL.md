# TrinityXSX i UCL dla PS5 w VS Code

**Na obciążonym PC otwórz `TrinityXSX-PS5-Lite.cmd` i naciśnij Ctrl+Shift+B.** To otwiera okno [bez zainstalowanych rozszerzeń](https://code.visualstudio.com/docs/configure/command-line) i uruchamia testy narzędzi dopiero po użyciu skrótu. Skrypt nie zamyka innych procesów. W terminalu wystarczy `python -B -X utf8 tools/ps5_ide.py offline`.

## Wybór środowiska

W PT44 UCL był programem Windows x64 uruchamianym przez Wine z vkd3d-proton. Natywny launcher PS5 to osobny kod C. Ta konfiguracja rozdziela oba cele.

| Rozwiązanie | Zakres i koszt | Zalecenie |
|---|---|---|
| VS Code na PC, Windows x64 przez Remote – SSH | Edytor wyświetla pliki. Na drugim komputerze działają indeksowanie, Rust, linker, testy i debugger. Zmiany mogą pozostawać w roboczej kopii na tym komputerze. | Pierwszy wybór przy codziennej pracy i nieopublikowanych zmianach. |
| GitHub Actions | Czysty, dostępny na GitHubie commit UCL. Maszyna tymczasowa bez gwarancji sprzętowego D3D12. Obowiązują limity konta. | Ręczny build i testy CPU bez stałego drugiego komputera. |
| Panel w TrinityXSX na PS5 | Może uruchamiać znane scenariusze Labu i zapisywać wyniki. | Propozycja kolejnego etapu. Zamykać panel przed pomiarem. |
| Osobna aplikacja z IDE lub payload na konsoli | Dodatkowe środowisko wykonawcze, zależności i zużycie wspólnej pamięci. Przeniesienie kompilacji UCL wymagałoby dostępnego tam zestawu narzędzi zgodnego z Windows MSVC. | W tym projekcie kompilować poza PS5. Konsolę przeznaczyć na pomiary. |

## Jak zacząć

1. Na maszynie wykonującej zadania przygotuj Python 3.11+ dostępny jako `python` i Git. Umieść katalogi obok siebie, np. `D:\dev\TrinityXSX` oraz `D:\dev\ucl`. Otwórz [TrinityXSX-PS5.code-workspace](../TrinityXSX-PS5.code-workspace). Przy innym położeniu UCL zmień ścieżkę folderu o nazwie `UCL` w kopii workspace. W CLI działa także `--ucl` lub `UCL_ROOT` dla ps5_ide.py.
2. Do pracy zdalnej zainstaluj lokalnie rozszerzenie Remote – SSH. W zwykłym oknie wybierz **Remote-SSH → Connect to Host**, połącz się ze swoim skonfigurowanym hostem Windows i otwórz plik workspace **na nim**. Na hoście zainstaluj Rust Analyzer i C/C++ według potrzeb. [Instrukcja Microsoft](https://code.visualstudio.com/docs/remote/ssh) opisuje obsługiwane hosty. Pliki nie synchronizują się automatycznie. Przed rozpoczęciem porównaj commit i robocze zmiany obu kopii.
3. Na hoście Rust zainstaluj Visual Studio Build Tools z C++ x64 i Windows SDK oraz stable Rust MSVC przez rustup. Do pierwszej kompilacji potrzebne są zależności Cargo w pamięci podręcznej lub dostęp do źródła pakietów. Użyj kompletnego repo UCL, także `library/menu.rs`, `Cargo.lock` i danych testowych. Do części testów graficznych potrzebujesz DXC i zgodnego GPU.
4. Wybierz **Terminal → Run Task → PS5 · Diagnostyka środowiska**. Sprawdź widoczny katalog, gałąź i SHA. W tym projekcie `xcl/`, bieżące UCL i historyczny build PT44 mogą zawierać różne zmiany. Spis narzędzi nie potwierdza działania linkera ani GPU.

**Wersja przenośna.** Zadanie „Spakuj IDE dla drugiego komputera” lub `python -B tools/pack_ps5_ide.py` tworzy ZIP w `.work/ps5-ide` i wypisuje SHA-256. Rozpakuj go w nowym katalogu. Zawiera konfigurację, skrypty, źródła C i testy offline. Osobno przygotuj UCL, VS Code, rozszerzenia, kompilatory i SDK. Paczka nie zawiera gier, logów, zawartości .work ani zmian z UCL. Testy offline działają też bez katalogu UCL.

## Zadania w bieżącym oknie

**Miejsce otwarcia projektu wybiera maszynę.** W lokalnym oknie polecenia UCL obciążają lokalny PC. Tylko zadania oznaczone „Actions” używają GitHub CLI. Otwarcie pliku i zapis kodu nie zlecają kompilacji. Wyłączono sprawdzanie Rust przy zapisie i ograniczono indeksowanie. W trybie Lite używaj terminala i zadań. F5 i pełne podpowiedzi wymagają zwykłego okna oraz rozszerzeń.

| Argument dla `python -B -X utf8 tools/ps5_ide.py` | Wynik |
|---|---|
| `doctor` | Ścieżki narzędzi, wolny RAM hosta Windows, stan UCL i rezerwacja komputera. |
| `offline` | Domyślne testy Pythona bez kompilacji i dostępu do konsoli. |
| `native` | Clang tworzy trzy pliki obiektowe C i bazę IntelliSense w `.work/ps5-ide/compile_commands.json`. Ustaw `LLVM_BIN` na katalog z clang i `PS5_SDK` na katalog zawierający `target/include`. Bez linkowania lub instalacji. |
| `check` | Kontrola biblioteki UCL, jeden proces roboczy Cargo. |
| `test --shard t-d3d12x-vram` | Jedna z ośmiu grup. Opcjonalnie `--filter nazwa`. Pojedyncza grupa nie daje pełnego pokrycia. Pełny przebieg na odpowiednim hoście wykonuje skrypt UCL `scripts/test.ps1 -Sharded -LibOnly`. |
| `debug` | Build Windows z symbolami. F5 uruchamia `ucl.exe --help` z zatrzymaniem na wejściu. Przed debugowaniem usuń zmienną UCL_HOST z otoczenia IDE. Dostępne jest też dołączenie do procesu Windows. |
| `release` | Build UCL dla Windows x64. W katalogu zadania znajdziesz kopię `ucl.exe`. To jeden składnik środowiska Wine. Instalator PS5 wymaga osobnego procesu przygotowania i testów. |
| `verify --output "katalog zadania"` | Kontrola statusu i sum SHA-256. Dla UCL dodaj `--expected-sha` z oczekiwaną pełną rewizją, aby wymagać czystego źródła. Sumy w tym samym archiwum służą wykrywaniu uszkodzeń. |

Dodaj `--plan` do kompilacji lub testów, aby tylko wyświetlić komendę. Wyniki lokalne lądują w osobnych katalogach `.work/ps5-ide/jobs`. Każdy zawiera `manifest.json` i `job.log`. Pliki pośrednie Cargo trafiają do `.work/ps5-ide/target`. Kod wyjścia 0 i status `partial` oznaczają pominięte testy lub sygnał SKIPPED. Liczba takich wierszy może różnić się od liczby testów. Wyniki z lokalnymi zmianami są oznaczane jako dirty. Sam SHA nie odtwarza tych zmian.

Lokalne zadania `check` i `test` wymagają 5120 MiB wolnego RAM na starcie. Dla `debug`, `release` i trybu `--ci` pozostaje 6144 MiB. IDE ponawia pomiar przed uruchomieniem Cargo. Również poza kolejką lokalne `check` i `test` podlegają ochronie pamięci. Testy działają w jednym wątku. Rzeczywiste zużycie zależy od wybranego zestawu testów. Na współdzielonej maszynie IDE respektuje `.work/pc-run.reserved` oraz rezerwacje busa v2 na build-box, a przy testach także bench-host i gpu-bench. Nie zwalnia cudzych rezerwacji.

## Wspólna kolejka lokalna na Windows

Zadania **UCL · Kolejka** w VS Code i polecenia poniżej korzystają z tej samej kolejki. Uruchom je w TrinityXSX. Każdy autor podaje własną nazwę. Przygotuj czysty commit w UCL. Przy lokalnych zmianach bez commitu użyj bezpośrednio `python -B tools/ps5_ide.py test --incremental --shard t-d3d12x-bind-pso --filter initial_evicted`.

```powershell
python -B tools/ide_queue.py test --agent codex --ucl D:/ucl --shard t-d3d12x-bind-pso --filter initial_evicted --filter indirect_resolution_
python -B tools/ide_queue.py status
```

Polecenia `test` i `check` zapisują zgłoszenie i czekają na wynik. Zostaw proces uruchomiony. Po zwolnieniu zajętego zasobu busa worker sam ponawia próbę rezerwacji. Przy braku busa działa lokalna blokada kolejki. Jedna osoba może też zebrać kilka zgłoszeń przed startem i wykonać je jednym poleceniem.

```powershell
python -B tools/ide_queue.py test --agent codex --ucl D:/ucl --shard t-d3d12x-bind-pso --filter initial_evicted --enqueue-only
python -B tools/ide_queue.py test --agent codex --ucl D:/ucl --shard t-d3d12x-bind-pso --filter indirect_resolution_ --enqueue-only
python -B tools/ide_queue.py run --ucl D:/ucl
```

- `run` opróżnia kolejkę dla wskazanego worktree i zgodnego środowiska. Zmiany zmiennych Rust, Cargo i UCL mogą dać odrębny profil. Przy wznowieniu użyj tej samej konfiguracji. Limit oczekiwania na paczkę wynosi domyślnie 1800 s (`--timeout`). Po kodzie 124 oczekujące wpisy pozostają w bazie. Przerwanej kompilacji nie powtarza się bez nowego zgłoszenia. Anulowanie własnego oczekującego wpisu umożliwia np. `python -B tools/ide_queue.py cancel --agent codex --id 12`.
- Łączenie wymaga tego samego katalogu, commitu, środowiska, trybu, zestawu funkcji i wariantu `--exact`. Pojedynczy przebieg libtest uwzględnia sumę filtrów. Brak filtra oznacza całą grupę. Każdy zgłoszony filtr wymaga co najmniej jednego potwierdzonego sukcesu. Kolejka zwraca kod 1 także dla wyniku niepełnego. Błąd całej paczki wymaga sprawdzenia wspólnego logu.
- Kolejka zajmuje kolejno `build-box`, `bench-host` i `gpu-bench`, również dla `check`. Do rozpoczęcia zadania potrzebuje 5120 MiB wolnego RAM. Uruchamia jedną kompilację i jeden wątek testów. Windows Job Object kończy własne procesy, gdy dostępna pamięć spadnie poniżej 600 MiB, pojawi się rezerwacja PC lub minie 1800 s pracy. W `manifest.json` pola `memory.start_free_mib` i `memory.min_free_mib` pokazują dostępny RAM przed uruchomieniem Cargo i najniższy odczyt podczas pracy.
- `.work/ps5-ide/queue/<id>.log` zapisuje przejęcie zasobów (`acquired`), zakończenie (`released exit=…`) lub odmowę (`rejected`). Pełny log i manifest są w `.work/ps5-ide/jobs/<batch>`. `status` pokazuje ostatnie 50 zgłoszeń. Każdy worktree ma własny katalog `.work/targets/<nazwa>-<skrót>/ide-incremental`. Zmiana filtrów pozwala ponownie użyć tej samej binarki. Pierwsze uruchomienie wymaga kompilacji zależności.
- Kolejka automatycznie włącza `--incremental` i linker `rust-lld`. Poza kolejką opcja działa tylko dla lokalnego `check` lub `test`. Można podać kilka grup po przecinku w `--shard`. Na maszynach z małą pamięcią zacznij od jednej grupy. Kompilacje CI, debug i release zachowują poprzednie ustawienia.

## Zlecenie do GitHub Actions

[GitHub wymaga](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow), żeby workflow znajdował się w domyślnej gałęzi. Potrzebujesz opublikowanego `.github/workflows/ps5-ide.yml` i narzędzi w TrinityXSX, uprawnień uruchamiania Actions oraz uwierzytelnionego `gh`. Checkout UCL musi być dostępny dla runnera. Workflow nie przekazuje kluczy do prywatnego drugiego repozytorium.

1. Wybierz **Actions · Podgląd lokalny**. Narzędzie odrzuca obce origin i lokalne zmiany. Dla nieopublikowanego worktree korzystaj z własnego komputera kompilującego.
2. Osobno wybierz **Actions · Zleć kompilację lub test na GitHub**. Ta operacja wysyła SHA, tryb oraz nazwę grupy. Skrypt wymaga lokalnej referencji origin zawierającej commit. Nie wykonuje push ani fetch. Runner ponownie sprawdza SHA i osiągalność w repozytorium.
3. **Actions · Pokaż ostatnie zadania** zwraca link do przebiegu. Pobierz artefakt z właściwego przebiegu w GitHubie i rozpakuj w nowym folderze. Wyniki są przechowywane przez trzy dni. Sprawdź pochodzenie zadania, a potem użyj **Actions · Zweryfikuj pobrany wynik i SHA**. Narzędzie nie uruchamia pobranego pliku.

## Pomiar PS5

Zadanie „Odczytaj raport z dysku” obsługuje zapisany raport benchmarku, `ram-report.json`, `summary.json` Labu PT44 lub katalog raportów. CLI przyjmuje `python -B tools/ide_results.py "ścieżka" --json`. Kod 0 oznacza odczyt bez jawnej awarii. Kod 1 oznacza awarię lub nieukończoną kolejkę, a 2 oznacza niepoprawne albo brakujące dane. Sygnał INCONCLUSIVE pozostaje nierozstrzygający.

Dla kolejnej wersji panelu TrinityXSX proponuję wybór gotowego testu RAM, GPU lub czasu klatki, zapis SHA i konfiguracji, dwa przebiegi A/B i B/A oraz eksport JSON. Porównuj tę samą scenę przy rozgrzanej pamięci shaderów. Rejestruj minimum wolnego RAM, użycie i budżet pamięci lokalnej GPU, p99 czasu klatki, FPS i zrzut kontrolny. Osobno mierz zimny start. Obecny zestaw działa bez połączenia z PS5 i nie instaluje panelu na konsoli.
