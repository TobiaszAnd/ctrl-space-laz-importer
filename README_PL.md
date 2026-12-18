<img src="assets/ctrl-space-logo.png" alt="Logo Ctrl+Space Architecture" width="160">

# Ctrl+Space  Architecture is loading…
# Geoportal LAZ importer

[English documentation](README.md)

**Wersja beta · 1.0.0-beta.12**<br>
**Autorzy**<br>
Tobiasz Chwalibóg<br>
Marcin Ciulkin

Dodatek do Blendera stworzony do importu chmur punktów LAS i LAZ z Geoportalu. Zgodność z plikami LAS/LAZ z innych źródeł może się różnić. Powstał do pracy nad własnymi projektami. Możesz go używać bezpłatnie, również w projektach komercyjnych.

## Instalacja

1. Pobierz z sekcji **Releases** plik `ctrl_space_laz_importer-1.0.0-beta.12.zip`.
2. Jeśli masz wcześniejszą wersję importera LAZ, wyłącz ją w preferencjach, aby uniknąć konfliktu operatorów.
3. W Blenderze otwórz **Edit → Preferences → Add-ons**, rozwiń menu w prawym górnym rogu i wybierz **Install from Disk**.
4. Wskaż pobrany ZIP bez rozpakowywania. Po instalacji sprawdź, czy rozszerzenie jest włączone.

**Środowisko tej bety** to Blender 5.2 na Windows x64. Biblioteki laspy i lazrs są w paczce. Instalacja dodatku z pobranego ZIP-a działa bez pobierania zależności.

## Język

Dodatek używa polskiego, gdy język interfejsu Blendera to polski. W pozostałych przypadkach wyświetla angielski. Jeśli w Blenderze wybierzesz automatyczny język interfejsu, Blender rozpozna ustawienia systemu. Przycisk **Otwórz README** w panelu **O dodatku i wsparcie** otwiera instrukcję w odpowiednim języku.

## Import chmury

1. Przygotuj lokalne pliki `.laz` lub `.las`.
2. Wybierz **File → Import → Chmura Punktów Geoportal** lub otwórz zakładkę **N → LAZ** w widoku 3D i kliknij **Importuj LAS / LAZ**.
3. Wskaż jeden plik albo kilka arkuszy. Każdy arkusz otrzyma kolekcję z podziałem na klasy punktów. Kolor RGB, jeśli jest w pliku, trafia do atrybutu `Col`.
4. W zakładce **LAZ** możesz zmienić widoczność klas, rozmiar i kolor punktów oraz niezależnie ustawić gęstość punktów w widoku 3D i renderze.

Pierwszy plik wyznacza lokalny początek dla kolejnych importów. Dodatek zachowuje wzajemne położenie arkuszy z tego samego układu współrzędnych. Pliki z różnych układów przygotuj we wspólnym układzie przed importem.

Przy dużych zbiorach zacznij od jednego arkusza. Zmniejsz **Widok 3D [%]** i użyj ręcznego odświeżania, jeśli widok reaguje wolno. Suwak zmienia wyświetlanie punktów. Pełna chmura pozostaje w scenie.

## Wyświetlanie i cieniowanie punktów

- **Widok 3D [%]** ustawia gęstość punktów podczas pracy. **Render [%]** ustawia gęstość w końcowym renderze. Ustaw **Render [%]** na 0%, żeby ukryć chmurę w renderze bez zmiany widoku 3D.
- Po zaimportowaniu chmury osobno włączysz **Cieniowanie w widoku 3D** i **Cieniowanie w renderze**. Wyłączony przełącznik daje kolor RGB niezależny od światła sceny. Włączony pozwala oświetleniu sceny wpływać na kolor. W widoku 3D efekt zobaczysz w podglądzie materiału lub trybie renderowanym.
- W ręcznym trybie odświeżania użyj przycisku **Zastosuj** po zmianie gęstości.

## Aktualizacje w Blenderze

Wybierz **O dodatku i wsparcie → Pomoc techniczna → Sprawdź aktualizacje**, aby porównać zainstalowaną wersję z najnowszym wydaniem. Przycisk działa też w instalacji z ZIP-a i korzysta z ustawienia dostępu do internetu w Blenderze. Jeśli dostęp jest wyłączony, wybierz **Zezwól i sprawdź aktualizacje** albo włącz **Preferencje → System → Sieć → Zezwól na dostęp do internetu (Allow Online Access)**. Jeśli Blender uruchomiono z parametrem `--offline-mode`, uruchom go ponownie bez tego parametru, aby sprawdzić aktualizacje w programie.

Aby otrzymywać powiadomienia o nowych wersjach, dodaj [repozytorium rozszerzenia](https://tobiaszand.github.io/ctrl-space-laz-importer/) i zainstaluj z niego dodatek. Jeżeli masz już wersję z lokalnego ZIP-a, wyłącz ją przed włączeniem kopii z repozytorium. Zostaw włączoną jedną kopię.

## Zgłoszenia

Kliknij **Zgłoś błąd** w panelu **O dodatku i wsparcie** lub pod przyciskiem **Importuj LAS / LAZ** po błędzie importu. Blender otworzy szkic publicznego [zgłoszenia na GitHubie](https://github.com/TobiaszAnd/ctrl-space-laz-importer/issues) z podstawowymi informacjami diagnostycznymi. Sprawdź treść przed wysłaniem. Po wykryciu błędu dodatek przygotowuje lokalny raport diagnostyczny. Opcja **Dołącz log z ostatniej sesji** dodaje ostatnie zdarzenia do treści zgłoszenia. **Otwórz raport diagnostyczny** pokazuje pełny raport do udostępnienia z bieżącej sesji. Raport pomija lokalne ścieżki, nazwy plików projektowych i surowe komunikaty zapisane w logu.

W zgłoszeniu podaj wersję Blendera, liczbę i rozmiar plików oraz kroki odtworzenia. Przycisk z ikoną dokumentu obok importu otwiera folder logów w katalogu danych użytkownika rozszerzeń Blendera. Przed wysłaniem logu sprawdź zapisane w nim lokalne ścieżki.

## Wesprzyj rozwój

Propozycja wsparcia pojawia się po piątym udanym imporcie, a następnie przy 50, 100, 150 i każdej kolejnej wielokrotności 50. Okno pokazuje łączną liczbę udanych importów i ma przyciski **BuyCoffee.to** oraz **Nie teraz**. Operacja, w której wczyta się co najmniej jeden plik, liczy się jako jeden import. Licznik jest zapisywany lokalnie między sesjami.

Jeśli importer oszczędził Ci czas przy projekcie lub wizualizacji, możesz postawić nam wirtualną kawę. Wpłaty pomagają znaleźć czas na testy z większymi chmurami, poprawki i kolejne wydania.

[Postaw kawę na BuyCoffee.to](https://buycoffee.to/ctrl.space.architecture)

Jeśli potrzebujesz optymalizacji pod konkretne dane, automatyzacji importu lub nowej funkcji dla biura, odezwij się na Instagramie lub Facebooku.

[YouTube](https://www.youtube.com/@CtrlSpaceArchitecture) · [Instagram](https://www.instagram.com/ctrl.space.architecture/) · [Facebook](https://www.facebook.com/ctrl.space.architecture/)

## Licencja

Kod dodatku jest udostępniony na licencji [GNU GPL v3 lub nowszej](LICENSE.txt). Pakiety laspy i lazrs zawierają własne teksty licencji w katalogach `.dist-info/licenses`. Logo Ctrl+Space Architecture identyfikuje autora i projekt.

## Publikacja aktualizacji

Zbuduj ZIP i opublikuj wydanie GitHub z odpowiadającym mu tagiem, np. `v1.0.0-beta.12`. Przed opublikowaniem dołącz `ctrl_space_laz_importer-1.0.0-beta.12.zip`. Workflow **Publish Blender update feed** publikuje na GitHub Pages najwyższą dostępną wersję, w tym bety.


### Powiadomienia o aktualizacjach

Po uruchomieniu Blendera dodatek sprawdza aktualizacje, jeśli włączono dostęp do internetu. Okno pokazuje opis zmian po polsku lub angielsku i oferuje opcje **Aktualizuj**, **Pomiń wersję** oraz **Nie pokazuj więcej**. Aktualizacja instaluje zweryfikowaną paczkę w tym samym repozytorium Blendera. Ręczne sprawdzanie pozostaje dostępne w sekcji **O dodatku i wsparcie**. Błędy połączenia nie wyświetlają komunikatów.

Przed zbudowaniem wydania zmień wersję i jednozdaniowe opisy po angielsku i polsku w `release-notes.json`. Proces publikacji kopiuje je do kanału aktualizacji.
