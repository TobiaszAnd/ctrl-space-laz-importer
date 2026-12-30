# SPDX-License-Identifier: GPL-3.0-or-later
"""Geoportal services; all network operations run outside Blender's main thread."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from functools import lru_cache
import math
import os
from pathlib import Path
import json
import re
import tempfile
import threading
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

EVRF = "PL-EVRF2007-NH"
KRON = "PL-KRON86-NH"
WFS_SOURCES = {
    EVRF: "https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarEVRF2007/WFS/Skorowidze",
    KRON: "https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarKRON86/WFS/Skorowidze",
}
BASEMAP = "https://mapy.geoportal.gov.pl/wss/service/WMTS/guest/wmts/BDOT10k-BDOO"
ORTHO = "https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WMS/StandardResolution"
UUG = "https://services.gugik.gov.pl/uug/"
POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="LAZ-map")
MAP_TILE_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="LAZ-basemap")
DOWNLOAD_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="LAZ-download")

def request(url, params=None, headers=None):
    if params:
        url += "?" + urlencode(params)
    return urlopen(Request(url, headers={"User-Agent": "CtrlSpace-LAZ-Importer/1.1", **(headers or {})}), timeout=25)

def xml(url, **params):
    with request(url, params) as response:
        return ET.fromstring(response.read())

@dataclass(frozen=True)
class ScanSource:
    datum: str
    url: str
    names: tuple


def layers():
    sources,failed = [],[]
    for datum,url in WFS_SOURCES.items():
        try:
            root = xml(url,SERVICE="WFS",VERSION="2.0.0",REQUEST="GetCapabilities")
            names = tuple(element.text for element in root.findall(".//{*}FeatureType/{*}Name")
                          if element.text and "LIDAR" in element.text)
            if not names:
                raise RuntimeError("No LiDAR index layers")
            sources.append(ScanSource(datum,url,names))
        except Exception as exc:
            print("Geoportal catalogue",datum,exc)
            failed.append(datum)
    return sources,failed


@dataclass(frozen=True)
class Tile:
    id: str
    name: str
    date: str
    density: float
    error: str
    crs: str
    url: str
    polygon: tuple
    height_crs: str = EVRF

    @property
    def year(self):
        return self.date[:4]

    @property
    def area(self):
        points = self.polygon
        return abs(sum(a[0]*b[1]-b[0]*a[1] for a,b in zip(points, points[1:]+points[:1]))) /2

    @property
    def center(self):
        return tuple(sum(p[i] for p in self.polygon)/len(self.polygon) for i in (0,1))

    @property
    def path_name(self):
        return sha256(self.url.encode()).hexdigest()[:12] + "_" + Path(urlsplit(self.url).path).name

    def contains(self, point):
        x,y = point
        inside = False
        for (ax,ay),(bx,by) in zip(self.polygon, self.polygon[1:]+self.polygon[:1]):
            if (ay > y) != (by > y) and x < (bx-ax)*(y-ay)/(by-ay)+ax:
                inside = not inside
        return inside

    def overlaps(self, bounds):
        """Separating-axis test against a map rectangle; touching edges do not count."""
        e,n,E,N = bounds
        rectangle = ((e,n),(E,n),(E,N),(e,N))
        axes = [(1,0),(0,1)]
        axes.extend((ay-by,bx-ax) for (ax,ay),(bx,by) in zip(self.polygon,self.polygon[1:]+self.polygon[:1]))
        for x,y in axes:
            a = [px*x+py*y for px,py in self.polygon]
            b = [px*x+py*y for px,py in rectangle]
            if max(a)<=min(b) or max(b)<=min(a):
                return False
        return True

def _feature_page(source, names, bounds, count, offset=0):
    e1,n1,e2,n2 = bounds
    root = xml(source.url,SERVICE="WFS",VERSION="2.0.0",REQUEST="GetFeature",
               TYPENAMES=",".join(names),SRSNAME="EPSG:2180",
               BBOX=f"{n1},{e1},{n2},{e2},EPSG:2180",COUNT=count,STARTINDEX=offset)
    if root.tag.endswith("ExceptionReport"):
        raise RuntimeError("WFS: " + "".join(root.itertext())[:180])
    # GetFeature for multiple types wraps the year-specific collections in
    # wfs:member elements. Only the inner members are actual scan records.
    return [member[0] for member in root.findall(".//{*}member")
            if len(member) and not member[0].tag.endswith("FeatureCollection")]


def _parse_tile(feature, source):
    def field(name):
        return feature.findtext("{*}"+name,default="") or ""
    date = feature.findtext("{*}akt_data/{*}timePosition") or field("akt_rok")
    url = field("url_do_pobrania").strip()
    parsed = urlsplit(url)
    if (parsed.scheme!="https" or parsed.hostname!="opendata.geoportal.gov.pl"
            or not parsed.path.lower().endswith((".laz",".las"))):
        return None
    coords = feature.find(".//{*}exterior//{*}posList")
    if coords is None or not coords.text:
        return None
    numbers = list(map(float,coords.text.split()))
    polygon = []
    for point in zip(numbers[1::2],numbers[::2]):  # WFS EPSG:2180 = north,east
        if not polygon or point != polygon[-1]:
            polygon.append(point)
    if len(polygon)>1 and polygon[0]==polygon[-1]:
        polygon.pop()
    if len(polygon)<3:
        return None
    match = re.search(r"\d+(?:[.,]\d+)?",field("char_przestrz"))
    datum = field("uklad_h").strip() or source.datum
    identifier = feature.get("{http://www.opengis.net/gml/3.2}id",url)
    return Tile(datum+":"+identifier,field("godlo"),date,
                float(match.group().replace(",",".")) if match else 0,
                field("blad_sr_wys"),field("uklad_xy"),url,tuple(polygon),datum)


def fetch_source(source, bounds):
    # A combined request retrieves ALL years of this vertical datum in one
    # round trip. If it fills the page, paginate by year for stable results.
    page_size = 1000
    features = _feature_page(source,source.names,bounds,page_size)
    if len(features)>=page_size:
        features = []
        for name in source.names:
            for offset in range(0,6000,500):
                page = _feature_page(source,(name,),bounds,500,offset)
                features.extend(page)
                if len(page)<500:
                    break
            else:
                raise RuntimeError("Too many tiles; zoom in")
    tiles = {}
    for feature in features:
        tile = _parse_tile(feature,source)
        if tile:
            tiles[tile.id] = tile
    return list(tiles.values())


@dataclass(frozen=True)
class MapRaster:
    bounds: tuple
    images: tuple  # (Path, image bounds) for each opaque or alpha map tile
    topographic: bool
    partial: bool = False


@dataclass(frozen=True)
class MatrixLevel:
    identifier: str
    resolution: float
    top_north: float
    left_east: float
    tile_width: int
    tile_height: int
    columns: int
    rows: int


@lru_cache(maxsize=1)
def matrix_levels():
    root = xml(BASEMAP,SERVICE="WMTS",VERSION="1.0.0",REQUEST="GetCapabilities")
    for matrix_set in root.findall(".//{*}Contents/{*}TileMatrixSet"):
        if matrix_set.findtext("{*}Identifier")!="EPSG:2180":
            continue
        levels = []
        for matrix in matrix_set.findall("{*}TileMatrix"):
            north,east = map(float,matrix.findtext("{*}TopLeftCorner").split())
            levels.append(MatrixLevel(matrix.findtext("{*}Identifier"),
                float(matrix.findtext("{*}ScaleDenominator"))*.00028,north,east,
                int(matrix.findtext("{*}TileWidth")),int(matrix.findtext("{*}TileHeight")),
                int(matrix.findtext("{*}MatrixWidth")),int(matrix.findtext("{*}MatrixHeight"))))
        if levels:
            return tuple(levels)
    raise RuntimeError("No EPSG:2180 basemap matrix")


def _atomic_png(file,data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("Map service returned no PNG")
    with tempfile.NamedTemporaryFile(dir=file.parent,suffix=".png.part",delete=False) as out:
        part = Path(out.name)
        try:
            out.write(data)
            out.close()
            part.replace(file)
        finally:
            out.close()
            part.unlink(missing_ok=True)


def _trim_pngs(folder,limit):
    try:
        images = sorted(folder.glob("*.png"),key=lambda p:p.stat().st_mtime,reverse=True)
        for old in images[limit:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def _basemap_tile(level,row,col,folder):
    filename = f"BDOT10k-{level.identifier.replace(':','-')}-{row}-{col}.png"
    file = folder/filename
    if not file.exists():
        params = dict(SERVICE="WMTS",VERSION="1.0.0",REQUEST="GetTile",
                      LAYER="BDOT10k",STYLE="default",FORMAT="image/png",
                      TILEMATRIXSET="EPSG:2180",TILEMATRIX=level.identifier,TILEROW=row,TILECOL=col)
        with request(BASEMAP,params) as response:
            data = response.read()
        if not data:
            # WMTS returns a zero-length HTTP 200 outside the national data
            # coverage. Leave those cells as the neutral map background.
            return None
        _atomic_png(file,data)
    else:
        try:
            os.utime(file,None)
        except OSError:
            pass
    dx,dy = level.resolution*level.tile_width,level.resolution*level.tile_height
    left,top = level.left_east+col*dx,level.top_north-row*dy
    return file,(left,top-dy,left+dx,top)


def basemap_image(bounds,size,folder):
    e,n,E,N = bounds
    resolution = max((E-e)/size[0],(N-n)/size[1])
    level = min(matrix_levels(),key=lambda m:abs(math.log(m.resolution/resolution)))
    dx,dy = level.resolution*level.tile_width,level.resolution*level.tile_height
    first_col = max(0,math.floor((e-level.left_east)/dx))
    last_col = min(level.columns-1,math.ceil((E-level.left_east)/dx)-1)
    first_row = max(0,math.floor((level.top_north-N)/dy))
    last_row = min(level.rows-1,math.ceil((level.top_north-n)/dy)-1)
    folder.mkdir(parents=True,exist_ok=True)
    futures = [MAP_TILE_POOL.submit(_basemap_tile,level,row,col,folder)
               for row in range(first_row,last_row+1)
               for col in range(first_col,last_col+1)]
    images,errors = [],0
    for future in futures:
        try:
            tile = future.result()
            if tile:
                images.append(tile)
        except Exception as exc:
            print("Geoportal basemap tile:",exc)
            errors += 1
    if errors and not images:
        raise RuntimeError("Basemap unavailable")
    _trim_pngs(folder,450)
    return MapRaster(bounds,tuple(images),True,bool(errors))


def map_image(bounds,size,ortho,folder):
    if not ortho:
        return basemap_image(bounds,size,folder/"basemap")
    params = dict(SERVICE="WMS",VERSION="1.1.1",REQUEST="GetMap",LAYERS="Raster",
                  STYLES="",SRS="EPSG:2180",BBOX=",".join(map(str,bounds)),
                  WIDTH=size[0],HEIGHT=size[1],FORMAT="image/png")
    folder.mkdir(parents=True,exist_ok=True)
    file = folder/(sha256((ORTHO+urlencode(params)).encode()).hexdigest()+".png")
    if not file.exists():
        with request(ORTHO,params) as response:
            _atomic_png(file,response.read())
        _trim_pngs(folder,100)
    return MapRaster(bounds,((file,bounds),),False)


def search(address):
    with request(UUG, {"request": "GetAddress", "address": address}) as response:
        data = json.load(response)
    results = []
    for item in data.get("results", {}).values():
        label = ", ".join(filter(None, [item.get("city"), item.get("street"), item.get("number"),
                                         item.get("county"), item.get("voivodeship")]))
        results.append((label, float(item["x"]), float(item["y"])))
    return results

# Geoportal supports HTTP byte ranges. Three streams give large files
# more bandwidth while keeping the number of simultaneous requests modest.
RANGE_STREAMS = 3
RANGE_MIN_SIZE = 12 * 1024 * 1024
READ_SIZE = 256 * 1024


def stream_download(url, part, cancel, progress):
    """Single HTTP stream, including servers that do not support ranges."""
    with request(url) as response, part.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        count = 0
        progress(0, total)
        last_update = time.monotonic()
        read = getattr(response, "read1", response.read)
        while True:
            if cancel.is_set():
                raise InterruptedError("Cancelled")
            chunk = read(READ_SIZE)
            if not chunk:
                break
            out.write(chunk)
            count += len(chunk)
            now = time.monotonic()
            if now-last_update >= .15:
                progress(count,total)
                last_update = now
        progress(count,total)
    if total and count != total:
        raise RuntimeError("Incomplete LAZ file")
    return count


def ranged_download(url, part, total, cancel, progress):
    """Download validated, disjoint ranges directly to one temporary file."""
    counts = [0] * RANGE_STREAMS
    lock = threading.Lock()
    abort = threading.Event()
    last_update = 0.0
    progress(0,total)
    with part.open("wb") as out:
        out.truncate(total)

    def transfer(index):
        nonlocal last_update
        start = total*index//RANGE_STREAMS
        stop = total*(index+1)//RANGE_STREAMS-1
        length = stop-start+1
        if cancel.is_set() or abort.is_set():
            raise InterruptedError("Cancelled")
        try:
            with request(url, headers={"Range": f"bytes={start}-{stop}",
                                       "Accept-Encoding": "identity"}) as response:
                content_range = response.headers.get("Content-Range", "")
                if response.status != 206 or content_range != f"bytes {start}-{stop}/{total}":
                    raise RuntimeError("Server did not return the requested byte range")
                with part.open("r+b", buffering=READ_SIZE) as out:
                    out.seek(start)
                    count = 0
                    read = getattr(response, "read1", response.read)
                    while count < length:
                        if cancel.is_set() or abort.is_set():
                            raise InterruptedError("Cancelled")
                        chunk = read(min(READ_SIZE,length-count))
                        if not chunk:
                            raise RuntimeError("Incomplete byte range")
                        out.write(chunk)
                        count += len(chunk)
                        with lock:
                            counts[index] = count
                            now = time.monotonic()
                            if now-last_update >= .15 or count==length:
                                progress(sum(counts),total)
                                last_update = now
                    if read(1):
                        raise RuntimeError("Byte range was longer than requested")
        except Exception:
            abort.set()
            raise

    with ThreadPoolExecutor(max_workers=RANGE_STREAMS,thread_name_prefix="LAZ-range") as executor:
        futures = [executor.submit(transfer,i) for i in range(RANGE_STREAMS)]
        errors = []
        for future in futures:
            try:
                future.result()
            except Exception as exc:
                errors.append(exc)
        if cancel.is_set():
            raise InterruptedError("Cancelled")
        if errors:
            # One rejected or broken range invalidates the combined file.
            raise RuntimeError("Range download failed") from errors[0]
    if sum(counts) != total or part.stat().st_size != total:
        raise RuntimeError("Incomplete range download")
    progress(total,total)
    return total


def download(tile, folder, cancel, progress, size_hint=None):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / tile.path_name
    if file.exists():
        with file.open("rb") as cached:
            if cached.read(4) == b"LASF":
                progress(0,0)
                return file
        file.unlink()
    with tempfile.NamedTemporaryFile(dir=folder,suffix=".part",delete=False) as out:
        part = Path(out.name)
    try:
        try:
            size = size_hint if size_hint and size_hint>0 else remote_size(tile,folder)
        except Exception:
            size = None
        if cancel.is_set():
            raise InterruptedError("Cancelled")
        if size and size>=RANGE_MIN_SIZE:
            try:
                count = ranged_download(tile.url,part,size,cancel,progress)
            except Exception:
                if cancel.is_set():
                    raise InterruptedError("Cancelled")
                # Some servers ignore Range or reject concurrent requests.
                # Restart with a regular transfer and never publish partial data.
                count = stream_download(tile.url,part,cancel,progress)
        else:
            count = stream_download(tile.url,part,cancel,progress)
        if cancel.is_set():
            raise InterruptedError("Cancelled")
        with part.open("rb") as check:
            if check.read(4) != b"LASF" or part.stat().st_size != count:
                raise RuntimeError("Incomplete LAZ file")
        part.replace(file)
        return file
    finally:
        part.unlink(missing_ok=True)


def remote_size(tile, folder):
    if (folder / tile.path_name).exists():
        return 0
    req = Request(tile.url, method="HEAD", headers={"User-Agent": "CtrlSpace-LAZ-Importer/1.1"})
    with urlopen(req, timeout=10) as response:
        size = response.headers.get("Content-Length")
        return int(size) if size else None
