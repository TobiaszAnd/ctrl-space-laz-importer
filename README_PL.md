<img src="assets/ctrl-space-logo.png" alt="Ctrl+Space Architecture" width="160">

# Ctrl+Space Architecture is loading…
## Importer LAZ Geoportal do Blendera

[English documentation](README.md)

Importuj chmury punktów LAS i LAZ z polskiego Geoportalu do Blendera. Łącz arkusze, włączaj i wyłączaj klasy punktów oraz ustawiaj wygląd chmury w widoku 3D i renderze.

**Beta 3** · Blender 5.2 · Windows x64 · Linux x64/ARM64 · macOS (Apple Silicon)

Tobiasz Chwalibóg · Marcin Ciulkin

## Instalacja

1. Pobierz ZIP z [Releases](https://github.com/TobiaszAnd/ctrl-space-laz-importer/releases).
2. W Blenderze otwórz **Edit → Preferences → Add-ons**, rozwiń menu w prawym górnym rogu i wybierz **Install from Disk**.
3. Wskaż ZIP bez rozpakowywania i włącz dodatek. Wcześniejszą kopię importera najpierw wyłącz.

## Mapa Geoportalu

1. W widoku 3D otwórz **N → LAZ → Pobierz z Geoportalu**, aby wyświetlić mapę bezpośrednio w Blenderze. Nie trzeba otwierać Geoportalu w przeglądarce.
2. Wyszukaj adres lub miejscowość i zatwierdź Enterem. Przybliż mapę kółkiem myszy.
3. Zaznacz arkusze na mapie, wybierz rocznik i gęstość, a następnie kliknij **Pobierz i importuj**.

- **Wycinek** — przełącz wybór z **Całe arkusze** na **Wycinek** i narysuj prostokąt, także na styku kilku arkuszy. Geoportal udostępnia tylko całe arkusze, więc dodatek je pobierze, przytnie i zachowa sam wycinek. Opcja **Zachowaj też całe arkusze** pozwala później wyciąć kolejny fragment bez ponownego pobierania.
- **Folder zapisu** — w polu **Zapis** wskaż własny folder na pliki LAZ. Puste pole oznacza folder domyślny.
- **Powrót na mapę** — mapa otwiera się w ostatnio oglądanym miejscu, także po ponownym uruchomieniu Blendera. **Pokaż ostatni import** przenosi do ostatnio pobranego terenu.

Dane są pobierane do lokalnej pamięci podręcznej dodatku. W trakcie pobierania możesz wrócić do widoku 3D. Postęp jest widoczny w panelu LAZ, a gotowe dane zostaną zaimportowane do wybranej sceny. Włącz dostęp do internetu w preferencjach Blendera. Mapa wyszukuje skany w układach PL-EVRF2007-NH i PL-KRON86-NH. Arkusze importowane do jednej sceny muszą mieć zgodny układ poziomy i wysokościowy; dodatek nie przelicza wysokości między układami. W przypadku starszej sceny o nieznanym układzie zacznij w nowej scenie. Pobieranie zależy od prędkości Geoportalu; tworzenie dużej chmury może chwilowo zablokować widok.

## Import chmury

1. Wybierz **File → Import → Chmura Punktów Geoportal** lub w widoku 3D otwórz **N → LAZ** i kliknij **Importuj LAS / LAZ**.
2. Wskaż jeden lub kilka plików. Każdy arkusz trafia do kolekcji z podziałem na klasy punktów.
3. Otwórz panel **LAZ**, aby sterować widocznością i wyglądem chmury.

Przy imporcie wielu arkuszy używaj plików w tym samym układzie współrzędnych, aby zachować ich wzajemne położenie.

## Sterowanie chmurą

- **Widoczność warstw** — w sekcji **Klasy we wszystkich arkuszach** włączaj i wyłączaj klasy punktów, np. grunt, roślinność lub budynki. Aby ukryć kolekcję tylko w jednym arkuszu, użyj Outlinera.
- **Poziom szczegółów (LOD)** — domyślnie włączony. Przerzedza odległe punkty i te poza kadrem, aby widok działał płynnie. Po wyłączeniu wszędzie widać taką samą część punktów, ustawianą osobno w polach **Widok 3D [%]** i **Render [%]**.
- **Budżet punktów [mln]** określa maksymalną liczbę widocznych punktów wszystkich chmur LAZ w milionach. Limit obowiązuje osobno w widoku 3D i renderze.
- **Dopasuj do komputera** — gdy komputer nie nadąża, pokazuje w widoku 3D mniej punktów, a gdy ma zapas mocy, przywraca je. Nie wpływa na render.
- **Pełna jakość [m]** określa odległość, do której punkty w kadrze zachowują oryginalną gęstość, jeśli pozwala na to budżet. Dalsze obszary i te poza kadrem otrzymują mniej punktów.
- **Skalowanie punktów LOD** określa siłę kompensacji mniejszej gęstości. Przy 0 zachowana jest bazowa średnica, przy 1 stosowane jest pełne powiększenie LOD. Domyślna wartość to 0,35.
- **Miarka** — przytrzymaj `Ctrl` podczas przesuwania końca miarki, aby przyciągnąć go do wyświetlanych punktów LAZ o oryginalnych współrzędnych. Przyciąganie do zwykłych siatek działa jak dotychczas. Dodatkowe wierzchołki są dostępne tylko w widoku, gdy aktywna jest miarka.
- **Średnica [m]** zmienia bazowy rozmiar punktów. LOD automatycznie skaluje średnicę.
- **Cieniowanie w widoku 3D** i **Cieniowanie w renderze** pozwalają uwzględnić oświetlenie sceny. Efekt w widoku 3D zobaczysz w podglądzie materiału lub trybie renderowanym.
- **Jasność**, **Kontrast** i **Nasycenie** zmieniają kolory RGB, jeśli plik je zawiera.

Przy dużych chmurach zmniejsz budżet punktów lub odległość pełnej jakości. Widok 3D korzysta z przygotowanej, zredukowanej chmury i odświeża ją po krótkim zatrzymaniu nawigacji, aby zachować płynność ruchu. Oryginalne współrzędne, klasy i kolory zostają zachowane. Aby ukryć chmurę w renderze, wyłącz jej widoczność dla renderowania w Outlinerze. Możesz też wybrać ręczne odświeżanie i kliknąć **Zastosuj** po zmianie ustawień.

## Układy współrzędnych

Dodatek obsługuje skany z obu katalogów Geoportalu, **LIDAR PL-EVRF2007-NH** oraz **LIDAR PL-KRON86-NH**. Import przetestowano na rzeczywistych danych obu układów. W jednej scenie zachowaj zgodny układ poziomy i wysokościowy. Dodatek nie transformuje współrzędnych między układami.

## Aktualizacje i pomoc

Przy włączonym dostępie do internetu dodatek może powiadomić o nowej wersji. Ręczne sprawdzanie znajdziesz w **O dodatku i wsparcie → Sprawdź aktualizacje**.

Jeśli coś nie działa, wybierz **Zgłoś błąd** w Blenderze lub [otwórz zgłoszenie na GitHubie](https://github.com/TobiaszAnd/ctrl-space-laz-importer/issues).

## Wesprzyj rozwój

Jeśli importer oszczędza Ci czas, możesz [postawić nam kawę](https://buycoffee.to/ctrl.space.architecture). W sprawie dodatkowych funkcji lub optymalizacji dla studia napisz na [Instagramie](https://www.instagram.com/ctrl.space.architecture/) lub [Facebooku](https://www.facebook.com/ctrl.space.architecture/).

[YouTube](https://www.youtube.com/@CtrlSpaceArchitecture) · [Licencja GPL v3 lub nowsza](LICENSE.txt)

Dodatek jest darmowy, również do projektów komercyjnych.
