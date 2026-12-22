#!/usr/bin/env python3
"""Build the data for the "Kam míří trhy" dashboard (trhy/index.html).

    python3 -I trhy/_update/build.py            # fetch, compute, write, check
    python3 -I trhy/_update/build.py --no-write # only print what would change
    python3 -I trhy/_update/build.py --cache DIR  # reuse downloads saved in DIR

What it does
1. Downloads market data from public endpoints (no API keys needed).
2. Reads the research inputs (forecasts, texts, sources) from inputs.json.
3. Computes a 12-month range for every asset and writes the JSON block
   <script id="data" type="application/json"> into ../index.html.
4. Checks the result and exits with code 1 if anything looks wrong.

If one download fails, the asset keeps its previous market data from
index.html and is marked "stale"; the page then says so.

The model (also explained on the page under "Jak to číst"):
* centre of the range = halfway (in log terms) between today's price and the
  median of the professional forecasts in inputs.json, but never more than
  half of the yearly volatility away from today's price;
* width = yearly volatility: average of the option-implied index (VIX1Y, VXN,
  GVZ, DVOL) and the realised volatility of the last years;
* bands = lognormal 50 % and 90 % intervals; bonds use a normal model of the
  10-year yield and turn it into a 12-month total return (coupon + price).
"""
import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import re
import sys
import time
import urllib.request
import zipfile
from statistics import NormalDist, median
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.normpath(os.path.join(HERE, '..', 'index.html'))
INPUTS = os.path.join(HERE, 'inputs.json')
UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/124 Safari/537.36')
NORM = NormalDist()
Z = [-1.6448536, -0.6744898, 0.0, 0.6744898, 1.6448536]   # 5, 25, 50, 75, 95 %
DATA_RE = re.compile(r'(<script id="data" type="application/json">)(.*?)(</script>)', re.S)
CRON_DAYS = [1, 5, 9, 13, 17, 21, 25, 29]                 # the scheduled task's days

# Asset definitions. Colours: categorical slots 1-5 of the validated dark palette.
ASSETS = [
    dict(id='spx', name='S&P 500', sub='americké akcie, 500 největších firem', color='#338ced',
         kind='price', dec=0, unit='bodů', implied='VIX1Y', impliedName='VIX1Y',
         realYears=3, perYear=252),
    dict(id='tech', name='Technologie', sub='americký tech sektor (ETF XLK)', color='#e76624',
         kind='price', dec=2, unit='USD', implied='VXN', impliedName='VXN',
         realYears=3, perYear=252),
    dict(id='bonds', name='Dluhopisy', sub='státní dluhopis USA na 10 let', color='#00a888',
         kind='yield', dec=2, unit='%', implied=None, impliedName=None,
         realYears=2, perYear=252),
    dict(id='gold', name='Zlato', sub='cena za trojskou unci', color='#d28e05',
         kind='price', dec=0, unit='USD', implied='GVZ', impliedName='GVZ',
         realYears=2, perYear=365),
    dict(id='btc', name='Bitcoin', sub='cena jednoho bitcoinu', color='#e24d8b',
         kind='price', dec=0, unit='USD', implied='DVOL', impliedName='DVOL',
         realYears=2, perYear=365),
]
THEME_TICKERS = ['xsd', 'xsw', 'xlc', 'xlu']


# --------------------------------------------------------------------------- fetching
class Fetcher:
    def __init__(self, cache=None):
        self.cache = cache
        if cache:
            os.makedirs(cache, exist_ok=True)

    def get(self, url, name, data=None, headers=None, tries=3):
        path = os.path.join(self.cache, name) if self.cache else None
        if path and os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, 'rb') as f:
                return f.read()
        h = {'User-Agent': UA, 'Accept': '*/*'}
        h.update(headers or {})
        err = None
        for i in range(tries):
            try:
                req = urllib.request.Request(url, data=data, headers=h)
                with urllib.request.urlopen(req, timeout=45) as r:
                    body = r.read()
                if not body:
                    raise RuntimeError('empty response')
                if path:
                    with open(path, 'wb') as f:
                        f.write(body)
                return body
            except Exception as e:  # noqa: BLE001 - report and retry
                err = e
                time.sleep(2 + 3 * i)
        raise RuntimeError(f'{name}: {err}')


def dedupe(rows):
    out = {}
    for d, v in rows:
        out[d] = v
    return sorted(out.items())


def parse_cboe(body):
    out = []
    for r in list(csv.reader(io.StringIO(body.decode('utf-8', 'replace'))))[1:]:
        if len(r) < 2:
            continue
        try:
            d = dt.datetime.strptime(r[0].strip(), '%m/%d/%Y').date()
            v = float(r[-1])
        except ValueError:
            continue
        if v > 0:
            out.append((d, v))
    return dedupe(out)


def cboe(f, sym):
    url = f'https://cdn.cboe.com/api/global/us_indices/daily_prices/{sym}_History.csv'
    s = parse_cboe(f.get(url, f'cboe_{sym}.csv'))
    if len(s) < 300:
        raise RuntimeError(f'Cboe {sym}: only {len(s)} rows')
    return s


def treasury_10y(f, today):
    rows = []
    for y in (today.year - 2, today.year - 1, today.year):
        url = ('https://home.treasury.gov/resource-center/data-chart-center/interest-rates/'
               f'daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve'
               f'&field_tdr_date_value={y}&page&_format=csv')
        try:
            body = f.get(url, f'treasury_{y}.csv')
        except RuntimeError:
            if y == today.year:      # early January: the new year's file can be empty
                continue
            raise
        for x in csv.DictReader(io.StringIO(body.decode('utf-8', 'replace'))):
            try:
                rows.append((dt.datetime.strptime(x['Date'], '%m/%d/%Y').date(), float(x['10 Yr'])))
            except (KeyError, ValueError, TypeError):
                continue
    s = dedupe(rows)
    if len(s) < 300:
        raise RuntimeError(f'Treasury: only {len(s)} rows')
    return s


def kraken(f, pair):
    url = f'https://api.kraken.com/0/public/OHLC?pair={pair}&interval=1440'
    d = json.loads(f.get(url, f'kraken_{pair}.json'))
    if d.get('error'):
        raise RuntimeError(f'Kraken {pair}: {d["error"]}')
    key = [k for k in d['result'] if k != 'last'][0]
    s = dedupe((dt.datetime.fromtimestamp(int(x[0]), dt.timezone.utc).date(), float(x[4]))
               for x in d['result'][key])
    if len(s) < 400:
        raise RuntimeError(f'Kraken {pair}: only {len(s)} rows')
    return s


def gold_spot(f):
    d = json.loads(f.get('https://api.gold-api.com/price/XAU', 'goldapi.json'))
    p = float(d['price'])
    if not 300 < p < 50000:
        raise RuntimeError(f'gold-api: odd price {p}')
    return p


def dvol(f, today):
    end = int(dt.datetime.combine(today, dt.time(23, 59), dt.timezone.utc).timestamp() * 1000)
    start = end - 40 * 86400 * 1000
    url = ('https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC'
           f'&resolution=86400&start_timestamp={start}&end_timestamp={end}')
    d = json.loads(f.get(url, 'deribit_dvol.json'))
    rows = sorted(d['result']['data'])
    s = [(dt.datetime.fromtimestamp(x[0] / 1000, dt.timezone.utc).date(), float(x[4])) for x in rows]
    if len(s) < 5:
        raise RuntimeError('DVOL: too few rows')
    return s


NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def xlsx_rows(body):
    """Minimal .xlsx reader (no openpyxl needed): rows of {column letter: text}."""
    z = zipfile.ZipFile(io.BytesIO(body))
    names = z.namelist()
    strings = []
    if 'xl/sharedStrings.xml' in names:
        for si in ET.fromstring(z.read('xl/sharedStrings.xml')).iter(NS + 'si'):
            strings.append(''.join(t.text or '' for t in si.iter(NS + 't')))
    sheet = sorted(n for n in names if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n))[0]
    rows = []
    for row in ET.fromstring(z.read(sheet)).iter(NS + 'row'):
        cells = {}
        for c in row.iter(NS + 'c'):
            col = re.sub(r'\d', '', c.get('r', ''))
            v = c.find(NS + 'v')
            if c.get('t') == 's' and v is not None:
                cells[col] = strings[int(v.text)]
            elif c.get('t') == 'inlineStr':
                cells[col] = ''.join(t.text or '' for t in c.iter(NS + 't'))
            else:
                cells[col] = v.text if v is not None else None
        rows.append(cells)
    return rows


def split_adjust(s):
    """SSGA NAV history is not split-adjusted: undo jumps of 1/k or k (k = 2..10)."""
    s = list(s)
    for i in range(len(s) - 1, 0, -1):
        r = s[i][1] / s[i - 1][1]
        for k in range(2, 11):
            hit = next((m for m in (1 / k, k) if abs(r / m - 1) < 0.04), None)
            if hit:
                s[:i] = [(d, v * hit) for d, v in s[:i]]
                break
    return s


def ssga(f, ticker):
    url = ('https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/'
           f'etfs/us/navhist-us-en-{ticker}.xlsx')
    out = []
    for cells in xlsx_rows(f.get(url, f'ssga_{ticker}.xlsx')):
        a, b = cells.get('A'), cells.get('B')
        try:
            nav = float(b)
        except (TypeError, ValueError):
            continue
        date = None
        a = (a or '').strip()
        for fmt in ('%d-%b-%Y', '%m/%d/%Y', '%Y-%m-%d'):
            try:
                date = dt.datetime.strptime(a, fmt).date()
                break
            except ValueError:
                pass
        if date is None:
            try:
                serial = float(a)
                if 30000 < serial < 80000:
                    date = dt.date(1899, 12, 30) + dt.timedelta(days=serial)
            except ValueError:
                pass
        if date and nav > 0:
            out.append((date, nav))
    s = split_adjust(dedupe(out))
    if len(s) < 500:
        raise RuntimeError(f'SSGA {ticker}: only {len(s)} rows')
    return s


def tradingview(f, tickers):
    cols = ['name', 'close', 'change', 'Perf.Y', 'Perf.All', 'High.All', 'description']
    body = json.dumps({'symbols': {'tickers': tickers}, 'columns': cols}).encode()
    raw = f.get('https://scanner.tradingview.com/america/scan', 'tradingview.json', data=body,
                headers={'Content-Type': 'application/json'})
    d = json.loads(raw)
    return {x['s']: dict(zip(cols, x['d'])) for x in d.get('data', [])}


# --------------------------------------------------------------------------- maths
def value_at(series, day):
    """Last value on or before day."""
    best = None
    for d, v in series:
        if d <= day:
            best = v
        else:
            break
    return best


def realized_vol(series, years, per_year, diff=False):
    start = series[-1][0] - dt.timedelta(days=round(365.25 * years))
    pts = [v for d, v in series if d >= start]
    r = [(pts[i] - pts[i - 1]) if diff else math.log(pts[i] / pts[i - 1]) for i in range(1, len(pts))]
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) * per_year)


def mean_last(series, n=5):
    vals = [v for _, v in series[-n:]]
    return sum(vals) / len(vals)


def bond_duration(y_pct, years=9):
    """Modified duration of a par bond with semi-annual coupons."""
    y = y_pct / 100
    return (1 - (1 + y / 2) ** (-2 * years)) / y


def verdict(c):
    """Direction label from the most likely 12-month change c."""
    if c >= 0.15:
        return 'up2', 'Nahoru'
    if c >= 0.03:
        return 'up1', 'Mírně nahoru'
    if c > -0.03:
        return 'flat', 'Spíš do strany'
    if c > -0.15:
        return 'down1', 'Mírně dolů'
    return 'down2', 'Dolů'


def spread_label(s):
    return 'malý' if s < 0.10 else ('střední' if s < 0.30 else 'velký')


def r4(x):
    """Round to 4 significant digits (keeps the JSON small)."""
    if x == 0 or x is None:
        return x
    return round(x, max(0, 3 - int(math.floor(math.log10(abs(x))))))


def next_update(today):
    for d in CRON_DAYS:
        if d > today.day:
            try:
                return dt.date(today.year, today.month, d)
            except ValueError:
                break
    y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return dt.date(y, m, 1)


def forecast_value(fc, history):
    """Forecast in the asset's own units: either 'value', or 'pct' from 'refDate'."""
    if 'value' in fc:
        return float(fc['value'])
    ref = value_at(history, dt.date.fromisoformat(fc['refDate']))
    if ref is None:
        raise ValueError(f'no price on {fc["refDate"]} for {fc["who"]}')
    return ref * (1 + float(fc['pct']))


def model(asset, mkt, inp, method):
    """Compute centre, bands, chance of a plus and the verdict for one asset."""
    hist = mkt['history']
    spot = mkt['spot']
    shrink, cap = method['shrink'], method['cap']
    fcs = []
    for fc in inp['forecasts']:
        v = forecast_value(fc, hist)
        fcs.append(dict(fc, v=r4(v)))
    med = median([x['v'] for x in fcs])
    days = round(365.25 * method['horizonMonths'] / 12)
    weeks = list(range(0, days + 1, 7))
    if weeks[-1] != days:
        weeks.append(days)
    out = dict(forecastMedian=r4(med), horizonDays=days)

    if asset['kind'] == 'price':
        sig = mkt['sigma']
        raw = shrink * math.log(med / spot)
        lim = cap * sig
        drift = max(-lim, min(lim, raw))
        fan = []
        for d in weeks:
            t = d / 365.25
            fan.append([d] + [r4(spot * math.exp(drift * t + z * sig * math.sqrt(t))) for z in Z])
        ret = [math.exp(drift + z * sig) - 1 for z in Z]
        p_up = NORM.cdf(drift / sig)
        spread = sig
        out.update(drift=round(drift, 4), capped=abs(raw) > lim, center=r4(spot * math.exp(drift)))
    else:  # yield: normal model of the 10-year yield, return = coupon - duration x change
        sig = mkt['sigma']                     # percentage points per year
        raw = shrink * (med - spot)
        lim = cap * sig
        dy = max(-lim, min(lim, raw))
        dur = bond_duration(spot)
        fan = []
        for d in weeks:
            t = d / 365.25
            fan.append([d] + [round(spot + dy * t + z * sig * math.sqrt(t), 3) for z in Z])
        mean_r = spot / 100 - dur * dy / 100
        sd_r = dur * sig / 100
        ret = [mean_r + z * sd_r for z in Z]
        p_up = NORM.cdf(mean_r / sd_r)
        spread = sd_r
        out.update(drift=round(dy, 4), capped=abs(raw) > lim, center=round(spot + dy, 3),
                   duration=round(dur, 2), retMean=round(mean_r, 4), retSd=round(sd_r, 4))
    code, label = verdict(ret[2])
    out.update(fan=fan, ret=[round(x, 4) for x in ret], pUp=round(p_up, 3),
               verdict=code, verdictLabel=label, spread=spread_label(spread),
               spreadSigma=round(spread, 4), forecasts=fcs)
    return out


# --------------------------------------------------------------------------- market data
def market_data(f, today, log):
    """Download everything; returns (assets, themes, quotes, problems)."""
    problems = []
    mk = {}

    def attempt(key, fn):
        try:
            mk[key] = fn()
        except Exception as e:  # noqa: BLE001
            problems.append(f'{key}: {e}')
            log(f'  ! {key} failed: {e}')

    attempt('spx', lambda: cboe(f, 'SPX'))
    attempt('VIX1Y', lambda: cboe(f, 'VIX1Y'))
    attempt('VXN', lambda: cboe(f, 'VXN'))
    attempt('GVZ', lambda: cboe(f, 'GVZ'))
    attempt('tech', lambda: ssga(f, 'xlk'))
    attempt('bonds', lambda: treasury_10y(f, today))
    attempt('gold', lambda: kraken(f, 'PAXGUSD'))
    attempt('goldSpot', lambda: gold_spot(f))
    attempt('btc', lambda: kraken(f, 'XBTUSD'))
    attempt('DVOL', lambda: dvol(f, today))
    for t in THEME_TICKERS:
        attempt(t, lambda t=t: ssga(f, t))
    return mk, problems


def build_asset_market(a, mk, prev):
    """Market part of one asset; falls back to the previous build if a source failed."""
    hist = mk.get(a['id'])
    imp = mk.get(a['implied']) if a['implied'] else None
    if hist is None or (a['implied'] and imp is None):
        if not prev:
            raise RuntimeError(f'{a["id"]}: no data and no previous build to fall back on')
        old = {k: prev[k] for k in ('history', 'spot', 'spotDate', 'sigma', 'sigmaImplied',
                                    'sigmaRealized', 'chg1y', 'fromHigh') if k in prev}
        old['history_series'] = [(dt.date.fromisoformat(d), v) for d, v in prev['history']]
        old['stale'] = True
        old['staleSince'] = prev.get('staleSince') or prev.get('spotDate')
        return old
    spot = hist[-1][1]
    spot_date = hist[-1][0]
    if a['id'] == 'gold' and mk.get('goldSpot'):
        spot = mk['goldSpot']                 # spot price; history is the PAXG token
        hist = hist[:-1] + [(spot_date, spot)]
    if a['kind'] == 'yield':
        real = realized_vol(hist, a['realYears'], a['perYear'], diff=True)
        sig, sig_imp = real, None
        chg = spot - value_at(hist, spot_date - dt.timedelta(days=365))
    else:
        real = realized_vol(hist, a['realYears'], a['perYear'])
        sig_imp = mean_last(imp) / 100
        sig = 0.5 * sig_imp + 0.5 * real
        chg = spot / value_at(hist, spot_date - dt.timedelta(days=365)) - 1
    year = [v for d, v in hist if d > spot_date - dt.timedelta(days=365)]
    from_high = (spot / max(year) - 1) if a['kind'] == 'price' else None
    keep = [(d, v) for d, v in hist if d >= spot_date - dt.timedelta(days=372)]
    return dict(history=[[d.isoformat(), r4(v)] for d, v in keep], history_series=hist,
                spot=r4(spot) if a['kind'] == 'price' else round(spot, 3), spotDate=spot_date.isoformat(),
                sigma=round(sig, 4), sigmaImplied=round(sig_imp, 4) if sig_imp else None,
                sigmaRealized=round(real, 4), chg1y=round(chg, 4),
                fromHigh=round(from_high, 4) if from_high is not None else None, stale=False)


def theme_market(t, mk, prev):
    s = mk.get(t)
    if s is None:
        if not prev:
            raise RuntimeError(f'theme {t}: no data and no previous build')
        return dict(prev, stale=True)
    last_d, last_v = s[-1]
    year = [(d, v) for d, v in s if d > last_d - dt.timedelta(days=365)]
    keep = [(d, v) for d, v in s if d >= last_d - dt.timedelta(days=372)]
    return dict(history=[[d.isoformat(), r4(v)] for d, v in keep[::2] + ([keep[-1]] if len(keep) % 2 == 0 else [])],
                price=r4(last_v), priceDate=last_d.isoformat(),
                chg1y=round(last_v / value_at(s, last_d - dt.timedelta(days=365)) - 1, 4),
                fromHigh=round(last_v / max(v for _, v in year) - 1, 4), stale=False)


# --------------------------------------------------------------------------- page I/O
def read_previous():
    if not os.path.exists(PAGE):
        return None
    with open(PAGE, encoding='utf-8') as fh:
        m = DATA_RE.search(fh.read())
    if not m:
        return None
    try:
        d = json.loads(m.group(2))
        return d if d.get('assets') else None
    except json.JSONDecodeError:
        return None


def write_page(data):
    with open(PAGE, encoding='utf-8') as fh:
        html = fh.read()
    blob = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    new, n = DATA_RE.subn(lambda m: m.group(1) + blob + m.group(3), html, count=1)
    if n != 1:
        raise RuntimeError('data block not found in index.html')
    with open(PAGE, 'w', encoding='utf-8') as fh:
        fh.write(new)


# --------------------------------------------------------------------------- checks
def check(data, today):
    errs, warns = [], []
    ids = [a['id'] for a in data['assets']]
    if ids != [a['id'] for a in ASSETS]:
        errs.append(f'assets {ids}')
    for a in data['assets']:
        n = a['id']
        h = a['history']
        if len(h) < 150:
            errs.append(f'{n}: history has {len(h)} points')
        if any(h[i][0] >= h[i + 1][0] for i in range(len(h) - 1)):
            errs.append(f'{n}: history dates not increasing')
        age = (today - dt.date.fromisoformat(a['spotDate'])).days
        if age > 7 and not a.get('stale'):
            errs.append(f'{n}: last price is {age} days old')
        if a.get('stale'):
            warns.append(f'{n}: STALE market data (since {a.get("staleSince")})')
        lo, hi = (0.03, 1.5) if a['kind'] == 'price' else (0.2, 3.0)
        if not lo <= a['sigma'] <= hi:
            errs.append(f'{n}: sigma {a["sigma"]} outside {lo}-{hi}')
        if not 0.02 <= a['pUp'] <= 0.98:
            errs.append(f'{n}: pUp {a["pUp"]}')
        if not -0.9 < a['ret'][0] < a['ret'][2] < a['ret'][4] < 5:
            errs.append(f'{n}: odd return bands {a["ret"]}')
        if not a['forecasts']:
            errs.append(f'{n}: no forecasts')
        for fc in a['forecasts']:
            if not str(fc.get('url', '')).startswith('https://'):
                errs.append(f'{n}: forecast "{fc.get("who")}" has no https url')
            try:
                fd = dt.date.fromisoformat(fc['date'])
                old = (today - fd).days
                if old > 150:
                    errs.append(f'{n}: forecast "{fc["who"]}" is {old} days old - replace or drop it')
                elif old > 100:
                    warns.append(f'{n}: forecast "{fc["who"]}" is {old} days old')
                if fd > today:
                    errs.append(f'{n}: forecast "{fc["who"]}" dated in the future')
            except (KeyError, ValueError):
                errs.append(f'{n}: forecast "{fc.get("who")}" has no valid date')
            ratio = fc['v'] / (a['spot'] if a['kind'] == 'price' else 1)
            if a['kind'] == 'price' and not 0.3 < ratio < 4:
                errs.append(f'{n}: forecast "{fc["who"]}" {fc["v"]} is far from the price {a["spot"]}')
        if not a.get('summary') or len(a['summary']) > 260:
            errs.append(f'{n}: summary missing or longer than 260 characters')
        if not 2 <= len(a.get('drivers', [])) <= 4:
            errs.append(f'{n}: needs 2-4 drivers')
    if not data.get('headline') or len(data['headline']) > 220:
        errs.append('headline missing or longer than 220 characters')
    if len(data.get('themes', [])) != len(THEME_TICKERS):
        errs.append('themes missing')
    for t in data.get('themes', []):
        if len(t.get('history', [])) < 80:
            errs.append(f'theme {t.get("ticker")}: short history')
        if not t.get('note') or len(t['note']) > 200:
            errs.append(f'theme {t.get("ticker")}: note missing or longer than 200 characters')
        if t.get('stale'):
            warns.append(f'theme {t.get("ticker")}: STALE')
    for i in data.get('ipos', []):
        if i.get('status') not in ('listed', 'filed', 'expected'):
            errs.append(f'IPO {i.get("name")}: bad status')
        if not str(i.get('url', '')).startswith('https://'):
            errs.append(f'IPO {i.get("name")}: no https url')
        if i.get('status') == 'listed' and not i.get('price'):
            warns.append(f'IPO {i.get("name")}: no current price')
    for s in data.get('sources', []):
        if not str(s.get('url', '')).startswith('https://'):
            errs.append(f'source "{s.get("label")}" has no https url')
    blob = json.dumps(data, ensure_ascii=False)
    for bad in ('NaN', 'Infinity'):
        if bad in blob:
            errs.append(f'{bad} in data')
    return errs, warns


# --------------------------------------------------------------------------- main
def fmt_pct(x):
    return f'{x * 100:+.1f} %'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', help='directory for downloads, reused on the same day (one subfolder per date)')
    ap.add_argument('--no-write', action='store_true')
    ap.add_argument('--today', help='override the build date (YYYY-MM-DD)')
    args = ap.parse_args()
    log = lambda s: print(s, file=sys.stderr)  # noqa: E731

    today = (dt.date.fromisoformat(args.today) if args.today
             else dt.datetime.now(ZoneInfo('Europe/Prague')).date())
    with open(INPUTS, encoding='utf-8') as fh:
        inp = json.load(fh)
    method = inp['method']
    prev = read_previous() or {}
    prev_assets = {a['id']: a for a in prev.get('assets', [])}
    prev_themes = {t['ticker']: t for t in prev.get('themes', [])}
    prev_ipos = {i['name']: i for i in prev.get('ipos', [])}
    prev_stocks = {s['tv']: s for s in prev.get('stocks', [])}

    # downloads are reused only within the same build date, never from an earlier run
    f = Fetcher(os.path.join(args.cache, today.isoformat()) if args.cache else None)
    log('Downloading market data ...')
    mk, problems = market_data(f, today, log)

    assets = []
    for a in ASSETS:
        m = build_asset_market(a, mk, prev_assets.get(a['id']))
        series = m.pop('history_series')
        info = inp['assets'][a['id']]
        calc = model(a, dict(m, history=series), info, method)
        assets.append(dict(
            {k: a[k] for k in ('id', 'name', 'sub', 'color', 'kind', 'dec', 'unit', 'impliedName')},
            **m, **calc, summary=info['summary'], drivers=info['drivers'],
            note=info.get('note', '')))

    themes = []
    for t in inp['themes']:
        tm = theme_market(t['id'], mk, prev_themes.get(t['ticker']))
        themes.append(dict(t, **{k: v for k, v in tm.items() if k not in t}))

    tickers = [s['tv'] for s in inp.get('stocks', [])] + [i['tv'] for i in inp['ipos'] if i.get('tv')]
    try:
        quotes = tradingview(f, tickers) if tickers else {}
    except Exception as e:  # noqa: BLE001
        quotes = None
        problems.append(f'tradingview: {e}')
        log(f'  ! tradingview failed: {e}')

    def quote(tv, prev_item):
        if quotes is not None and tv in quotes and quotes[tv].get('close'):
            q = quotes[tv]
            return dict(price=r4(q['close']), chg1y=round(q['Perf.Y'] / 100, 4) if q.get('Perf.Y') is not None else None,
                        high=r4(q['High.All']) if q.get('High.All') else None, priceDate=today.isoformat(), stale=False)
        if prev_item and prev_item.get('price'):
            return {k: prev_item.get(k) for k in ('price', 'chg1y', 'high', 'priceDate')} | {'stale': True}
        return dict(price=None, stale=True)

    stocks = [dict(s, **quote(s['tv'], prev_stocks.get(s['tv']))) for s in inp.get('stocks', [])]
    ipos = []
    for i in inp['ipos']:
        item = dict(i)
        if i.get('tv'):
            item.update(quote(i['tv'], prev_ipos.get(i['name'])))
        ipos.append(item)

    # one de-duplicated source list for the page (one line per article)
    sources, seen = [], set()

    def add_source(label, url):
        if url and url not in seen:
            seen.add(url)
            sources.append(dict(label=label, url=url))
    for a in assets:
        by_url = {}
        for fc in a['forecasts']:
            by_url.setdefault(fc['url'], (fc.get('source', 'zdroj'), []))[1].append(re.sub(r' \(.*\)$', '', fc['who']))
        for url, (src, firms) in by_url.items():
            who = f'{len(firms)} prognóz' if len(firms) > 3 else ', '.join(firms)
            add_source(f'{a["name"]}: {src} – {who}', url)
    for t in themes:
        for s in t.get('sources', []):
            add_source(f'{t["name"]}: {s["label"]}', s['url'])
    for i in ipos:
        add_source(f'IPO {i["name"]}: {i.get("source", "zdroj")}', i['url'])
    for s in inp.get('stocks', []):
        for x in s.get('sources', []):
            add_source(f'{s["name"]}: {x["label"]}', x['url'])
    for s in inp.get('extraSources', []):
        add_source(s['label'], s['url'])

    data = dict(
        asOf=today.isoformat(),
        marketDate=max(a['spotDate'] for a in assets),
        nextUpdate=next_update(today).isoformat(),
        horizonMonths=method['horizonMonths'],
        method=method,
        headline=inp['headline'],
        techIntro=inp.get('techIntro', ''),
        assets=assets, themes=themes, stocks=stocks, ipos=ipos,
        sources=sources, dataSources=inp.get('dataSources', []),
        problems=problems,
    )
    errs, warns = check(data, today)

    print(f'Build {today}  (market date {data["marketDate"]}, next update {data["nextUpdate"]})')
    for a in assets:
        if a['kind'] == 'price':
            print(f'  {a["name"]:<12} {a["spot"]:>10} 1y {fmt_pct(a["chg1y"])}  sigma {a["sigma"]:.3f}'
                  f'  median fc {a["forecastMedian"]}  centre {a["center"]} ({fmt_pct(a["ret"][2])})'
                  f'{" CAPPED" if a["capped"] else ""}  50%: {a["fan"][-1][2]}-{a["fan"][-1][4]}'
                  f'  90%: {a["fan"][-1][1]}-{a["fan"][-1][5]}  P(+) {a["pUp"]:.0%}  {a["verdictLabel"]}'
                  f'{"  STALE" if a.get("stale") else ""}')
        else:
            print(f'  {a["name"]:<12} {a["spot"]:>9}% 1y {a["chg1y"]:+.2f} pb  sigma {a["sigma"]:.2f} pb'
                  f'  median fc {a["forecastMedian"]}%  centre {a["center"]}%  return {fmt_pct(a["ret"][2])}'
                  f'  90%: {fmt_pct(a["ret"][0])}..{fmt_pct(a["ret"][4])}  P(+) {a["pUp"]:.0%}  {a["verdictLabel"]}')
    for t in themes:
        print(f'  theme {t["ticker"]:<4} {t["price"]:>8} 1y {fmt_pct(t["chg1y"])}  from high {fmt_pct(t["fromHigh"])}')
    for s in stocks + [i for i in ipos if i.get('tv')]:
        print(f'  quote {s.get("name"):<10} {s.get("price")}  {"STALE" if s.get("stale") else ""}')
    for w in warns:
        print('  warning:', w)
    for e in errs:
        print('  ERROR:', e)
    if errs:
        print('Not written: fix the errors above.')
        return 1
    if args.no_write:
        print('OK (not written: --no-write)')
        return 0
    write_page(data)
    print(f'OK: wrote {os.path.relpath(PAGE)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
