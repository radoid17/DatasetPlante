"""Rate-limited HTTP and exact profile lookup. Only RHS needs a URL index."""
import gzip
import re
import time
import threading
from email.utils import parsedate_to_datetime
from urllib import robotparser
from urllib.parse import urlsplit, urljoin, quote_plus, unquote
from xml.etree import ElementTree as ET
import requests
from profiles import extract

SOURCES=("RHS","NC State","Oregon State","Gardeners World","PFAF","Plant Care Book")
INDEX="https://www.rhs.org.uk/sitemap_index.xml"
AGENT="Member3Bot"
class Blocked(RuntimeError):
    pass

class AccessDenied(Blocked):
    """Leave this source alone, without recording a species miss."""

class Unavailable(Blocked):
    """Retry budget exhausted. Skip a secondary site for this batch."""

class RateLimited(AccessDenied):
    def __init__(self,host,status,wait):
        super().__init__(f"HTTP {status} at {host}. Retry-After: {wait or 'unspecified'}")
        try:
            self.seconds=max(0,int(wait))
        except ValueError:
            try:
                self.seconds=max(0,parsedate_to_datetime(wait).timestamp()-time.time())
            except (TypeError,ValueError,OverflowError):
                self.seconds=900

class Client:
    def __init__(self, delay):
        self.delay=delay
        self.rules={}
        self.last={}
        # A redirect can land on another worker's host. Serialize the entire
        # robots/request cycle by actual destination, not just by source name.
        self.sessions={}
        self.locks={}
        self.guard=threading.Lock()
        self.cancel=threading.Event()
        self.requests=0

    def request(self,url,delay):
        host=urlsplit(url).netloc
        for attempt in range(3):
            if self.cancel.wait(max(0,self.last.get(host,0)+delay-time.monotonic())):
                raise Unavailable("Lookup cancelled")
            with self.guard:
                self.requests+=1
            try:
                response=self.sessions[host].get(url,timeout=(10,40),allow_redirects=False)
            except requests.RequestException as exc:
                if attempt==2:
                    raise Unavailable(str(exc)) from exc
            else:
                if response.status_code not in (429,500,502,503,504):
                    return response
                wait=response.headers.get("Retry-After","")
                if response.status_code==429 or wait:
                    raise RateLimited(host,response.status_code,wait)
            finally:
                self.last[host]=time.monotonic()
            if attempt<2 and self.cancel.wait(2**(attempt+1)):
                raise Unavailable("Lookup cancelled")
        raise Unavailable(f"Repeated server errors: {url}")

    def get(self,url):
        for _ in range(6):
            parts=urlsplit(url)
            host=parts.netloc
            if parts.scheme!="https" or host not in {"www.rhs.org.uk","rhs.org.uk","plants.ces.ncsu.edu","pfaf.org","www.pfaf.org","plantcarebook.com","www.plantcarebook.com","landscapeplants.oregonstate.edu","www.gardenersworld.com","gardenersworld.com"}:
                raise Blocked("Unexpected destination: "+url)
            with self.guard:
                if host not in self.locks:
                    session=requests.Session()
                    session.headers["User-Agent"]=AGENT+"/1.0 (university plant research)"
                    self.sessions[host]=session
                    self.locks[host]=threading.Lock()
                lock=self.locks[host]
            with lock:
                if host not in self.rules:
                    robot=self.request("https://"+host+"/robots.txt",self.delay)
                    policy=robotparser.RobotFileParser()
                    if robot.status_code in (404,410):
                        policy.parse([])
                    elif robot.status_code==200 and "<html" not in robot.text.lower():
                        policy.parse(robot.text.splitlines())
                    else:
                        raise AccessDenied(f"Cannot verify robots.txt for {host}: HTTP {robot.status_code}")
                    self.rules[host]=policy
                policy=self.rules[host]
                if not policy.can_fetch(AGENT,url):
                    raise AccessDenied("robots.txt disallows "+url)
                rate=policy.request_rate(AGENT)
                delay=max(self.delay,policy.crawl_delay(AGENT) or 0,rate.seconds/rate.requests if rate else 0)
                r=self.request(url,delay)
            if r.is_redirect:
                url=urljoin(url,r.headers["Location"])
                continue
            if r.status_code in (404,410):
                return None,url
            if r.status_code in (401,403,451):
                raise AccessDenied(f"HTTP {r.status_code} at {url}")
            if r.status_code!=200:
                raise Blocked(f"HTTP {r.status_code} at {url}")
            if re.search(rb"<title[^>]*>\s*(?:just a moment|access denied|attention required|captcha|robot check)",r.content,re.I):
                raise AccessDenied("Access challenge at "+url)
            return r.content,url
        raise Blocked("Too many redirects: "+url)

def rhs_index(client,names,log):
    # Read routing metadata only. Discard all URLs outside the supplied list.
    wanted={name.lower().replace(" ","-"):name for name in names}
    found={}
    pending=[INDEX]
    visited=set()
    while pending:
        url=pending.pop(0)
        if url in visited:
            continue
        visited.add(url)
        log(f"RHS URL index  {len(visited):>3}   {len(found):,} exact matches so far   {url}")
        data,_=client.get(url)
        if not data:
            raise Blocked("Missing RHS sitemap: "+url)
        if data.startswith(b"\x1f\x8b"):
            data=gzip.decompress(data)
        root=ET.fromstring(data)
        links=[node.text.strip() for node in root.iter() if node.tag.split("}")[-1]=="loc" and node.text]
        if root.tag.endswith("sitemapindex"):
            plant_maps=[s for s in links if "plant" in s.lower() and "advice" not in s.lower()]
            pending.extend(plant_maps or links)
        elif root.tag.endswith("urlset"):
            for link in links:
                path=unquote(urlsplit(link).path).lower()
                m=re.fullmatch(r"/plants/\d+/([a-z-]+?)(?:-\d+)?/details/?",path)
                if m and m[1] in wanted:
                    found.setdefault(wanted[m[1]],[]).append(link)
        else:
            raise Blocked("RHS returned an unexpected sitemap format.")
    if not found:
        raise Blocked("No RHS matches. Verify the sitemap structure before continuing.")
    return found

def lookup(client,source,name,index,known=()):
    q=quote_plus(name)
    slug=name.lower().replace(" ","-")
    urls={
        "RHS":index.get(name,[]),
        "NC State":[f"https://plants.ces.ncsu.edu/plants/{slug}/"],
        "Oregon State":[f"https://landscapeplants.oregonstate.edu/plants/{slug}"],
        "Gardeners World":[f"https://www.gardenersworld.com/plants/{slug}/"],
        "PFAF":[f"https://pfaf.org/user/Plant.aspx?LatinName={q}"],
        "Plant Care Book":[f"https://plantcarebook.com/plant/{slug}"]
    }
    for url in urls[source]:
        data,final=client.get(url)
        if not data:
            continue
        fields=extract(source,name,data,known)
        if fields is not None:
            return final,fields
        if source=="NC State" and getattr(client,"verbose",False):
            from bs4 import BeautifulSoup
            page=BeautifulSoup(data,"html.parser")
            print(f"  NC State rejected {final} | title: {str(page.title)[:160]} | heading: {str(page.h1)[:160]}")
    return None,{}
