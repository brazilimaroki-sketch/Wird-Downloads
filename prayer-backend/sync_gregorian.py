#!/usr/bin/env python3
"""Mirror publicly linked Ministry Gregorian JSON tables without executing JavaScript."""
import argparse, calendar, datetime as dt, hashlib, html.parser, json, re, sys, time, ssl, urllib.request
from pathlib import Path
from urllib.parse import urljoin,urlparse
HOME="https://www.habous.gov.ma/"
HOSTS={"www.habous.gov.ma","habous.gov.ma"}
COLS=["Fajr","Chorouq","Dhuhr","Asr","Maghrib","Ishae"]
KEYS=["Fajr","Sunrise","Dhuhr","Asr","Maghrib","Isha"]
WRAPPER=re.compile(r"\s*\(\s*window\.HORAIRES_MOIS\s*=\s*window\.HORAIRES_MOIS\s*\|\|\s*\[\s*\]\s*\)\s*\.push\s*\(\s*(\{.*\})\s*\)\s*;?\s*",re.S)
PATH=re.compile(r"/data/horaires-(\d{4}-(?:0[1-9]|1[0-2]))\.js")
CLOCK=re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
def official(url):
    u=urlparse(url)
    return u.scheme=="https" and u.hostname in HOSTS and not u.username and not u.password and u.port is None and not u.fragment
class Links(html.parser.HTMLParser):
    def __init__(self):
        super().__init__();self.files={}
    def handle_starttag(self,tag,attrs):
        if tag!="script":return
        src=dict(attrs).get("src")
        if not src:return
        url=urljoin(HOME,src);match=PATH.fullmatch(urlparse(url).path)
        if official(url) and match:self.files[match[1]]=url
class MinistryRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not official(newurl):raise ValueError("non-Ministry redirect")
        return super().redirect_request(req,fp,code,msg,headers,newurl)
def get(url):
    if not official(url):raise ValueError("non-Ministry URL")
    req=urllib.request.Request(url,headers={"User-Agent":"Wird prayer data sync/1.1.2","Accept":"text/html,application/javascript"})
    ctx=ssl.create_default_context()
    # Reuse the repository's verified supplementary CA files when installed.
    certs=Path(__file__).resolve().parent/"certs"
    if certs.is_dir():
        for name,digest in [("sectigo_root_r46","7bb647a62aeeac88bf257aa522d01ffea395e0ab45c73f93f65654ec38f25a06"),("sectigo_dv_r36","8c54c334b66ba4e426772af4a3f9136c19a1aec729fdb28c535c07a5a4ef22e0")]:
            pem=certs/(name+".pem")
            if hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.read_text())).hexdigest()!=digest:raise ValueError("CA fingerprint mismatch")
            ctx.load_verify_locations(cafile=str(pem))
    opener=urllib.request.build_opener(MinistryRedirect(),urllib.request.HTTPSHandler(context=ctx))
    with opener.open(req,timeout=25) as r:
        if not official(r.geturl()) or r.status!=200:raise ValueError("non-Ministry response")
        data=r.read(2_097_153)
    if len(data)>2_097_152:raise ValueError("response too large")
    return data.decode("utf-8-sig")
def norm(s):
    return re.sub(r"\s+"," ",s.strip().translate(str.maketrans("أإآىة","ااايه")))
def convert(raw,url,month,catalog,now):
    matched=WRAPPER.fullmatch(raw.lstrip("\ufeff"))
    if not matched:raise ValueError("invalid wrapper")
    data=json.loads(matched.group(1))
    year,mon=map(int,month.split("-"));maximum=calendar.monthrange(year,mon)[1]
    if (data["annee"],data["mois"],data["fuseau"],data["cols"])!=(year,mon,"GMT",COLS):raise ValueError("wrong month, zone or columns")
    expected={r["id"]:r["name"] for r in catalog}
    if len(expected)!=191 or 303 not in expected or 94 not in expected:raise ValueError("invalid city catalog")
    source={}
    for city in data["villes"]:
        cid=city["c"]
        if cid in source:raise ValueError("duplicate city")
        source[cid]=city
    if set(source)!=(set(expected)-{303}):raise ValueError("incomplete or changed 190-city source")
    # Ministry's own portal indexes each row by Gregorian day - 1 and supports
    # partial publications. Require a common nonempty prefix across every city.
    lengths={len(city["h"]) for city in source.values()}
    if len(lengths)!=1 or not 1<=next(iter(lengths))<=maximum:
        raise ValueError(f"{month}: inconsistent day coverage, expected 1..{maximum}, got {sorted(lengths)}")
    count=next(iter(lengths))
    out={}
    for cid,name in expected.items():
        city=source[94 if cid==303 else cid]
        if norm(city["n"])!=norm(name):raise ValueError(f"city name mismatch: {cid}")
        if len(city["h"])!=count:raise ValueError(f"{month}: city {cid} inconsistent day coverage")
        rows=[]
        for i,values in enumerate(city["h"],1):
            if len(values)!=6 or not all(isinstance(v,str) and CLOCK.fullmatch(v) for v in values) or any(a>=b for a,b in zip(values,values[1:])):raise ValueError(f"invalid clocks: {cid}, day {i}")
            rows.append(dict(cityId=cid,city=name,dateKey=f"{month}-{i:02}",times=dict(zip(KEYS,values)),source="official"))
        out[cid]=dict(schema=1,calendar="gregorian",cityId=cid,city=name,timezone="UTC",source="habous.gov.ma",sourceUrl=url,fetchedAt=now,firstDate=rows[0]["dateKey"],lastDate=rows[-1]["dateKey"],days=rows)
    return out
def produce(out,month,tables):
    # Stage a complete month first; old data remain untouched when fetch/validation fails.
    target=out/"api"/"v2"/month
    target.mkdir(parents=True,exist_ok=True)
    digest=hashlib.sha256()
    for cid,table in tables.items():
        path=target/f"{cid}.json"
        if path.exists():
            try:old=json.loads(path.read_text())
            except (OSError,ValueError):continue
            if (old.get("cityId")==cid and old.get("firstDate")==table["firstDate"]
                and isinstance(old.get("days"),list) and len(old["days"])>len(table["days"])):
                raise ValueError(f"{month}: coverage regressed for city {cid}; preserving previous published table")
    for cid,table in sorted(tables.items()):
        path=target/f"{cid}.json"
        # Skip an unchanged official month so daily schedules do not commit timestamp-only changes.
        if path.exists():
            try:
                old=json.loads(path.read_text())
                if all(old.get(k)==v for k,v in table.items() if k!="fetchedAt"):table["fetchedAt"]=old["fetchedAt"]
            except Exception:pass
        encoded=json.dumps(table,ensure_ascii=False,separators=(",",":")).encode()
        tmp=path.with_suffix(".tmp");tmp.write_bytes(encoded);tmp.replace(path);digest.update(encoded)
    print(f"{month}: {len(tables)} city IDs, sha256 {digest.hexdigest()}")
def sync_linked(out,current,selected,catalog):
    # Validate and write the mandatory current publication independently.
    # Invalid optional months are logged but never suppress the current one.
    tables=convert(get(selected[current]),selected[current],current,catalog,int(time.time()*1000))
    produce(out,current,tables)
    for month,url in sorted(selected.items()):
        if month==current:continue
        try:
            tables=convert(get(url),url,month,catalog,int(time.time()*1000))
            produce(out,month,tables)
        except Exception as e:
            print(f"{month}: optional publication skipped: {e}",file=sys.stderr)
def main():
    p=argparse.ArgumentParser();p.add_argument("--catalog",type=Path,required=True);p.add_argument("--out",type=Path,required=True);p.add_argument("--year",type=int,default=dt.datetime.now(dt.timezone.utc).year);p.add_argument("--fixture",type=Path);p.add_argument("--month");args=p.parse_args()
    catalog=json.loads(args.catalog.read_text())
    if args.fixture:
        if not args.month:raise ValueError("--fixture requires --month")
        tables=convert(args.fixture.read_text(),HOME+f"data/horaires-{args.month}.js",args.month,catalog,int(time.time()*1000));produce(args.out,args.month,tables);return
    links=Links();links.feed(get(HOME))
    today=dt.datetime.now(dt.timezone.utc).date();current=today.strftime("%Y-%m")
    next_month=(today.replace(day=28)+dt.timedelta(days=4)).replace(day=1).strftime("%Y-%m")
    selected={m:u for m,u in links.files.items() if m.startswith(f"{args.year:04}-") or m==next_month}
    if current not in selected:raise ValueError("current Gregorian month not published; preserve existing mirror")
    sync_linked(args.out,current,selected,catalog)
if __name__=="__main__":main()
