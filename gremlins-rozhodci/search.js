// Hledání v pravidlech bez AI: porovná kmeny slov z otázky s otázkami, klíčovými slovy a odpověďmi.
{
  const STOP = new Set(("a aby ale ani asi az bude budu by bych byt co do i ja jak jako je jen jeste ji jich jim jo jsem jsi jsou k kde kdyz ke ktera ktere ktery " +
    "mam mas mi muj muze muzes muzu my na nad ne nebo neco nejak nem nez nic no o od on ona oni pak po pod podle pro prosim proste proti prosty pri s se si " +
    "smi smim sve svoje svou svuj svym ta tady tak taky te ten tedy to toho tom tu ty u uz v ve vsak z za ze zda karta karty kartu kartou kartam kartach kartami karte hra hry hre hrat funguje fungovat dela udela jaky jaka jake jakou jakym jsou bude budou da daji jde nejake nejaky nejaka rict znamena prave tohle").split(" "));
  // Slova, která hráči říkají jinak než pravidla
  const SAME = { permanentka: "permanent", permanentky: "permanent", permanenty: "permanent", blueprint: "plan", planek: "plan", zdroj: "surovina", zdroje: "surovina", zdroju: "surovina",
    resource: "surovina", resources: "surovina", resourcy: "surovina", prestiz: "bod", prestize: "bod", skore: "bod", klobouk: "bod", klobouku: "bod", karet: "karet", ruce: "ruky", ruka: "ruky",
    kolo: "kolo", kola: "kolo", dobrat: "dobirani", dobiram: "dobirani", dobiraji: "dobirani", doberu: "dobirani", liznu: "lizat", lizu: "lizat", balik: "balicek", baliku: "balicek", deck: "balicek",
    ukradne: "ukrast", ukradnout: "ukrast", ukradl: "ukrast", ukradli: "ukrast", ukradnu: "ukrast", ukradnou: "ukrast", krade: "ukrast", kradez: "ukrast", kradou: "ukrast", sebere: "ukrast", vezme: "ukrast",
    zaplatit: "platit", zaplatim: "platit", platim: "platit", platba: "platit", platby: "platit", neplatim: "platit", zaplati: "platit",
    dokoncim: "dokoncit", dokoncil: "dokoncit", dokonceny: "dokoncit", dokonceni: "dokoncit", hotovy: "dokoncit", splnit: "dokoncit", splnim: "dokoncit",
    mulligan: "vymena", vymenit: "vymena", vymenim: "vymena", fake: "falesny", blafovat: "falesny", blaf: "falesny", tymy: "tym", tymu: "tym", tymech: "tym", vitez: "vyhrat", vyhraje: "vyhrat", vyhrava: "vyhrat", vitezi: "vyhrat",
    dojdou: "dosel", dojde: "dosel", dosly: "dosel", dochazi: "dosel", minus: "zaporne", minusu: "zaporne", minusove: "zaporne", nerozhodne: "remiza", remizu: "remiza", obal: "obaly", sleeves: "obaly" };

  const plain = (t) => t.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
  const words = (t) => plain(t).match(/[a-z0-9]+|[\u0400-\u04ff]+/g) || [];
  const stem = (w) => {
    w = SAME[w] || w;
    if (w.length <= 3 || /^\d+$/.test(w)) return w;
    if (w.length === 4) return w.replace(/[aeiouy]$/, "");
    return w.slice(0, w.length <= 6 ? 4 : w.length === 7 ? 5 : 6);
  };
  const near = (a, b) => a === b || (a.length > 3 && b.length > 3 && (a.startsWith(b) || b.startsWith(a)));

  globalThis.makeSearch = (entries) => {
    const docs = entries.map((e) => {
      const bag = new Map();
      const put = (text, weight) => { for (const w of words(text)) { const s = stem(w); if (!STOP.has(w)) bag.set(s, Math.max(bag.get(s) || 0, weight)); } };
      put(e.a, 1); put(e.k, 2.6); put(e.q, 3);
      return { e, bag, title: new Set(words(e.q).filter((w) => !STOP.has(w)).map(stem)),
        name: e.card ? words(e.q.replace(/\(.*\)/, "")).filter((w) => w.length > 2 && !/^(the|and|with)$/.test(w)) : [] };
    });
    const df = new Map();
    for (const d of docs) for (const s of d.bag.keys()) df.set(s, (df.get(s) || 0) + 1);
    const idf = (s) => { let n = 0; for (const [t, c] of df) if (near(s, t)) n += c; return n ? Math.log(1 + docs.length / n) : 0; };

    return (query, limit = 4) => {
      const said = words(query);
      const all = [...new Set(words(query).filter((w) => !STOP.has(w)).map(stem))];
      if (!all.length) return [];
      const weight = new Map(all.map((s) => [s, idf(s)]));
      const max = all.reduce((sum, s) => sum + 3 * (weight.get(s) || 2.5), 0);
      return docs.map((d) => {
        let score = 0;
        for (const s of all) {
          let best = 0;
          for (const [t, w] of d.bag) if (w > best && near(s, t)) best = s === t ? w : w * 0.85;
          score += best * weight.get(s);
        }
        // Kolik z nadpisu pravidla otázka pokrývá: při shodě vyhraje přesnější nadpis
        if (score && d.title.size) score *= 1 + 0.35 * [...d.title].filter((t) => all.some((s) => near(s, t))).length / d.title.size;
        // Jméno karty v otázce, i skloňované („usurperem“), má vždycky přednost
        const named = d.name.length > 0 && d.name.every((n) => said.some((w) => w.startsWith(n)));
        return { entry: d.e, score: named ? score + max : score, sure: named ? 1 : Math.min(1, score / max) };
      }).filter((r) => r.score > 0).sort((a, b) => b.score - a.score).slice(0, limit);
    };
  };
}
