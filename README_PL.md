<img src="assets/ctrl-space-logo.png" alt="Ctrl+Space Architecture" width="160">

# Ctrl+Space Architecture is loading…
## Importer LAZ Geoportal do Blendera

[English documentation](README.md)

Importuj chmury punktów LAS i LAZ z polskiego Geoportalu do Blendera. Łącz arkusze, włączaj i wyłączaj klasy punktów oraz ustawiaj wygląd chmury w widoku 3D i renderze.

**Beta publiczna 1** · Blender 5.2 · Windows x64

Tobiasz Chwalibóg · Marcin Ciulkin

## Instalacja

1. Pobierz ZIP z [Releases](https://github.com/TobiaszAnd/ctrl-space-laz-importer/releases).
2. W Blenderze otwórz **Edit → Preferences → Add-ons**, rozwiń menu w prawym górnym rogu i wybierz **Install from Disk**.
3. Wskaż ZIP bez rozpakowywania i włącz dodatek. Wcześniejszą kopię importera najpierw wyłącz.

## Import chmury

1. Wybierz **File → Import → Chmura Punktów Geoportal** lub w widoku 3D otwórz **N → LAZ** i kliknij **Importuj LAS / LAZ**.
2. Wskaż jeden lub kilka plików. Każdy arkusz trafia do kolekcji z podziałem na klasy punktów.
3. Otwórz panel **LAZ**, aby sterować widocznością i wyglądem chmury.

Przy imporcie wielu arkuszy używaj plików w tym samym układzie współrzędnych, aby zachować ich wzajemne położenie.

## Sterowanie chmurą

- **Widoczność warstw** — w sekcji **Klasy we wszystkich arkuszach** włączaj i wyłączaj klasy punktów, np. grunt, roślinność lub budynki. Aby ukryć kolekcję tylko w jednym arkuszu, użyj Outlinera.
- **Widok 3D [%]** i **Render [%]** niezależnie ustawiają gęstość punktów. Render ustawiony na 0% ukrywa chmurę w renderze.
- **Średnica [m]** zmienia rozmiar punktów.
- **Cieniowanie w widoku 3D** i **Cieniowanie w renderze** pozwalają uwzględnić oświetlenie sceny. Efekt w widoku 3D zobaczysz w podglądzie materiału lub trybie renderowanym.
- **Jasność**, **Kontrast** i **Nasycenie** zmieniają kolory RGB, jeśli plik je zawiera.

Przy dużych chmurach zmniejsz gęstość widoku 3D. Możesz też wybrać ręczne odświeżanie i kliknąć **Zastosuj** po zmianie ustawień.

## Układy współrzędnych

Dodatek był testowany na **LIDAR PL-EVRF2007-NH**. Nie ma gwarancji poprawnego działania dla **LIDAR PL-KRON86-NH**. Jeśli potrzebujesz obsługi PL-KRON86-NH, [napisz do nas](https://www.instagram.com/ctrl.space.architecture/) i podeślij przykładowe dane lub ich opis.

## Aktualizacje i pomoc

Przy włączonym dostępie do internetu dodatek może powiadomić o nowej wersji. Ręczne sprawdzanie znajdziesz w **O dodatku i wsparcie → Sprawdź aktualizacje**.

Jeśli coś nie działa, wybierz **Zgłoś błąd** w Blenderze lub [otwórz zgłoszenie na GitHubie](https://github.com/TobiaszAnd/ctrl-space-laz-importer/issues).

## Wesprzyj rozwój

Jeśli importer oszczędza Ci czas, możesz [postawić nam kawę](https://buycoffee.to/ctrl.space.architecture). W sprawie dodatkowych funkcji lub optymalizacji dla studia napisz na [Instagramie](https://www.instagram.com/ctrl.space.architecture/) lub [Facebooku](https://www.facebook.com/ctrl.space.architecture/).

[YouTube](https://www.youtube.com/@CtrlSpaceArchitecture) · [Licencja GPL v3 lub nowsza](LICENSE.txt)

Dodatek jest darmowy, również do projektów komercyjnych.
