# Aktualizace stránky „Kam míří trhy“ (`trhy/`)

Runbook pro naplánovanou úlohu, která stránku obnovuje každé 4 dny
(1., 5., 9., 13., 17., 21., 25. a 29. den v měsíci, brzy ráno pražského času).
Živá stránka: https://esotericgrizzly.github.io/public-projects/trhy/

Složka `_update/` začíná podtržítkem, takže ji GitHub Pages (Jekyll) nezveřejňuje
jako stránku – jen leží v repozitáři.

| Soubor | Co dělá |
|---|---|
| `inputs.json` | výzkum: prognózy bank se zdroji, krátké české texty, AI témata, IPO radar |
| `build.py` | stáhne tržní data, spočítá pásma a zapíše JSON blok `<script id="data">` do `../index.html`, pak vše zkontroluje |
| `check.js` | vykreslí stránku v headless Chromiu (desktop + telefon), hledá chyby a uloží screenshoty |

Nic jiného v `index.html` při běžné aktualizaci neměň (vzhled a texty „Jak to číst“ jsou pevné).

## Postup

1. **Aktuální stav.** Začni vždy z aktuální `main`: `git fetch origin main && git checkout -B main origin/main`
   (co z dřívějšího běhu nedošlo na `main`, je stejně zastaralé). Pak
   `python3 -I trhy/_update/build.py --no-write --cache /tmp/trhy-cache` – vypíše dnešní čísla
   se stávajícími prognózami a varování (např. stárnoucí prognózy). Stažená data se v `--cache`
   ukládají do podsložky s dnešním datem, takže se nikdy nepoužijí data z minulého běhu.
2. **Výzkum (web).** Hledej zprávy z posledních ~6 týdnů, přednostně Reuters, Bloomberg,
   CNBC, FT, Kitco, The Block, poznámky bank. U každého aktiva:
   - **S&P 500** – cíle velkých bank na konec příštího roku (Reuters je pravidelně sčítá).
     Od poloviny prosince se přechází na cíle pro konec dalšího roku.
   - **Technologie (ETF XLK)** – nejnovější FactSet *Earnings Insight* (vychází každý pátek,
     PDF `https://advantage.factset.com/hubfs/Website/Resources%20Section/Research%20Desk/Earnings%20Insight/EarningsInsight_MMDDYY.pdf`):
     „bottom-up“ očekávaná změna IT sektoru v % a datum zavíracích cen, ke kterým se vztahuje
     (`pct` + `refDate`). Plus cíle bank pro Nasdaq 100 (`pct` vůči dni prognózy).
   - **Dluhopisy** – prognózy výnosu 10letého dluhopisu USA na konec příštího roku (v %).
   - **Zlato** – prognózy bank (konec příštího roku, případně 12 měsíců / průměr roku).
   - **Bitcoin** – prognózy bank a velkých analytiků (12 měsíců / konec příštího roku).
   - **AI témata** (čipy XSD, software XSW, platformy XLC, energie XLU) – co se změnilo a proč;
     poznámky musí sedět k aktuálnímu vývoji.
   - **IPO radar** – nová velká tech/AI IPO, podané žádosti, data; uprav stavy
     (`listed` / `filed` / `expected`). Nejvýš ~6 karet; IPO starší než 12 měsíců vyřaď.
     U `listed` vyplň `tv` (TradingView ticker, např. `NASDAQ:ANT`), `ipoPrice`, `date`.
3. **Pravidla pro prognózy v `inputs.json`.**
   - Každá má `who`, `value` (nebo `pct` + `refDate`), `horizon`, `date` (den zveřejnění),
     `source` a `url` (https). Žádné vymyšlené ani odhadnuté hodnoty.
   - Novější prognóza téže firmy nahrazuje starší. Prognózy starší než ~120 dní vyřaď
     (`build.py` je od 100 dní hlásí, od 150 dní odmítne stránku zapsat).
   - Pokud možno aspoň 3 prognózy na aktivum. Když nic nového není, nech platné staré.
   - Číselný rozsah (např. „60–90 tis.“) zapiš jako jeho střed a uveď to v `who`.
4. **Texty** (česky, krátce, srozumitelně pro klienty, bez žargonu a bez rad typu „kupte“):
   - `headline` ≤ 220 znaků – shrnutí, které sedí k vypočteným verdiktům (spusť build a podívej se).
   - u aktiva `summary` ≤ 260 znaků, 2–4 `drivers` (`"s": "+"` nebo `"-"`), volitelně `note`.
   - u témat `note` ≤ 200 znaků a `tag` (2–3 slova). Nepiš čísla, která stránka ukazuje sama
     (změna za rok, odstup od maxima) – zastarala by.
   - nastav `updated` na dnešní datum.
5. **Build.** `python3 -I trhy/_update/build.py --cache /tmp/trhy-cache` – musí skončit `OK: wrote`.
   Chyby oprav v `inputs.json`. Když selže zdroj dat, aktivum dostane příznak „stale“
   a stránka to přizná; pokud selhávají víc než dva zdroje, zjisti proč (adresy jsou v `build.py`).
6. **Kontrola vzhledu.** `node trhy/_update/check.js /tmp/trhy-shots` – musí vypsat `Render check OK`.
   Podívej se aspoň na horní část `/tmp/trhy-shots/desktop.png`.
7. **Kontrola smyslu.** Když se střed některého aktiva posunul o víc než ~10 procentních bodů
   nebo šance na plus o víc než 15 bodů, ověř vstupy (překlep v prognóze, špatný `refDate`…).
8. **Zveřejnění.** `git add trhy && git commit -m "Update trhy YYYY-MM-DD"` a
   `git push origin HEAD:main`. Když je push odmítnut, `git pull --rebase origin main` a znovu.
9. **Ověření.** Za 1–2 minuty musí živá stránka ukazovat dnešní datum:
   `curl -s https://esotericgrizzly.github.io/public-projects/trhy/ | grep -o '"asOf":"[0-9-]*"'`
10. **Soukromí.** Stránka je veřejná: žádná osobní data, jména klientů ani nic ze soukromých poznámek.

## Model (pro kontrolu výsledků)

- střed = polovina cesty (v logaritmu) mezi dnešní cenou a mediánem prognóz
  (`method.shrink` = 0,5), nejvýš `method.cap` = 0,5 ročního σ od dnešní ceny;
- σ = průměr opčního indexu (VIX1Y, VXN, GVZ, DVOL; průměr 5 dní) a realizované volatility
  (3 roky S&P a XLK, 2 roky zlato a bitcoin);
- pásma 50 % a 90 % z lognormálního rozdělení; dluhopisy: normální model výnosu,
  výnos z držení = kupón − durace × změna výnosu;
- verdikt podle nejpravděpodobnější změny: ≥ +15 % Nahoru, ≥ +3 % Mírně nahoru,
  do ±3 % Spíš do strany, ≤ −3 % Mírně dolů, ≤ −15 % Dolů.
