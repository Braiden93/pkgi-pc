"""PySN-based official Sony Title Update & Firmware lookup client.

Adapted from AphelionWasTaken/PySN to return structured CatalogItem entries
that merge directly into PKGi-PC's catalog and download queue.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import requests
import urllib3
import yaml

from .models import CatalogItem, ContentType, HashAlgorithm, Region, SplitPiece, detect_region

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Official Sony HMAC-SHA256 keys (from PySN) for PS4 and PS Vita update XML endpoints
_VITA_HMAC_KEY = bytes.fromhex("E5E278AA1EE34082A088279C83F9BBC806821C52F2AB5D2B4ABD995450355114")
_PS4_HMAC_KEY = bytes.fromhex("AD62E37F905E06BC19593142281C112CEC0E7EC3E97EFDCAEFCDBAAFA6378D84")
_PS5_FW_OBF = "tJMRE80IbXnE9YuG0jzTXgKEjIMoabr6"

PS3_FW_LOCALES = ["us", "eu", "jp", "kr", "uk", "mx", "au", "sa", "tw", "ru", "br"]
VITA_FW_LOCALES = ["us", "eu", "jp", "kr", "uk", "mx", "au", "sa", "tw", "ru", "cn"]
PS45_FW_LOCALES = ["us", "eu", "jp", "kr", "uk", "mx", "au", "sa", "tw", "ru", "cn", "br"]

_LOCALE_TO_REGION = {
    "US": Region.USA,
    "MX": Region.USA,
    "BR": Region.USA,
    "EU": Region.EUR,
    "UK": Region.EUR,
    "AU": Region.EUR,
    "RU": Region.EUR,
    "SA": Region.EUR,
    "JP": Region.JPN,
    "KR": Region.ASA,
    "TW": Region.ASA,
    "CN": Region.ASA,
}


class PySNClient:
    """Client for official Sony PlayStation title updates and firmware."""

    def __init__(self, timeout: int = 12) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "PKGi-PC/0.1 (PySN)"})

    def build_update_xml_url(self, title_id: str, console: str = "PS3") -> str:
        tid = title_id.strip().upper()
        payload = f"np_{tid}".encode("utf-8")
        if console == "PS Vita":
            digest = hmac.new(_VITA_HMAC_KEY, payload, hashlib.sha256).hexdigest()
            return f"https://gs-sec.ww.np.dl.playstation.net/pl/np/{tid}/{digest}/{tid}-ver.xml"
        if console == "PS4":
            digest = hmac.new(_PS4_HMAC_KEY, payload, hashlib.sha256).hexdigest()
            return f"https://gs-sec.ww.np.dl.playstation.net/plo/np/{tid}/{digest}/{tid}-ver.xml"
        return f"https://a0.ww.np.dl.playstation.net/tpl/np/{tid}/{tid}-ver.xml"

    def lookup_title_updates(self, title_id: str, console: str = "PS3") -> tuple[list[CatalogItem], str]:
        """Lookup official title updates for a PS3, PS4, or PS Vita Title ID.

        Returns (items, status_message).
        """
        tid = title_id.strip().upper()
        if not re.match(r"^[A-Z]{4}\d{5}$", tid):
            return [], f"Invalid Title ID format: {tid} (expected e.g. BCUS98114 or NPUB30001)"

        if console == "PS5":
            return [], "PlayStation 5 title updates are not supported by Sony's legacy XML endpoint."

        xml_url = self.build_update_xml_url(tid, console)
        try:
            resp = self.session.get(xml_url, verify=False, timeout=self.timeout)
        except requests.RequestException as exc:
            return [], f"Network error looking up {tid}: {exc}"

        if resp.status_code == 404:
            return [], f"No official updates found for {tid} ({console})."
        if resp.status_code != 200:
            return [], f"Sony server returned HTTP {resp.status_code} for {tid}."
        if not resp.text.strip():
            return [], f"No updates available for {tid}."

        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError as exc:
            return [], f"Failed to parse Sony update XML for {tid}: {exc}"

        return self.parse_update_xml(root, tid, console)

    def parse_update_xml(self, root: ET.Element, title_id: str, console: str = "PS3") -> tuple[list[CatalogItem], str]:
        """Parse a Sony *-ver.xml document into CatalogItem objects (testable offline)."""
        tid = title_id.strip().upper()
        title_node = root.find("./tag/package/paramsfo/TITLE")
        if title_node is None:
            title_node = root.find("./tag/package/paramsfo/")
        game_name = (title_node.text or tid).replace("\n", " ").strip() if title_node is not None else tid

        for tp in root.iter("titlepatch"):
            if tp.get("titleid"):
                tid = tp.get("titleid", tid).upper()

        items: list[CatalogItem] = []
        region = detect_region("", tid)

        # Standard <package> updates
        for pkg in root.iter("package"):
            ver = pkg.get("version", "")
            min_fw = pkg.get("ps3_system_ver", "") or pkg.get("psp2_system_ver", "")

            if console == "PS4":
                man_url = pkg.get("manifest_url", "")
                if man_url:
                    ps4_items = self._fetch_ps4_manifest_items(pkg, man_url, tid, game_name, ver, region)
                    items.extend(ps4_items)
                continue

            url = pkg.get("url", "")
            if not url:
                continue
            sha1 = pkg.get("sha1sum", "")
            size = int(pkg.get("size", "0") or 0)
            cid = f"UP0000-{tid}_00-UPDATE{ver.replace('.', '')}"
            items.append(
                CatalogItem(
                    content_id=cid,
                    name=f"{game_name} [Update v{ver}]",
                    url=url,
                    content_type=ContentType.UPDATE,
                    region=region,
                    description=f"Official {console} Title Update v{ver}" + (f" (Min FW {min_fw})" if min_fw else ""),
                    size=size,
                    checksum=sha1,
                    hash_algorithm=HashAlgorithm.PS3_PKG_SHA1 if sha1 else HashAlgorithm.NONE,
                    source="pysn_update",
                    console=console,
                    version=ver,
                    min_fw=min_fw,
                    title_id=tid,
                )
            )

            # PS3 DRM-free <url> elements inside <package> (PySN search_no_drm)
            if console == "PS3":
                for url_elem in pkg.findall(".//url"):
                    drm_url = url_elem.get("url", "")
                    if not drm_url:
                        continue
                    drm_sha1 = url_elem.get("sha1sum", "")
                    drm_size = int(url_elem.get("size", "0") or 0)
                    base_name = drm_url.rsplit("/", 1)[-1]
                    items.append(
                        CatalogItem(
                            content_id=f"UP0000-{tid}_00-DRMFR{ver.replace('.', '')}",
                            name=f"{game_name} [Update v{ver} DRM-Free]",
                            url=drm_url,
                            content_type=ContentType.UPDATE,
                            region=region,
                            description=f"Official PS3 DRM-Free Update v{ver}",
                            size=drm_size,
                            checksum=drm_sha1,
                            hash_algorithm=HashAlgorithm.PS3_PKG_SHA1 if drm_sha1 else HashAlgorithm.NONE,
                            source="pysn_drm_free",
                            console="PS3",
                            version=ver,
                            min_fw=min_fw,
                            title_id=tid,
                            filename_override=f"DRM-Free_{base_name}",
                        )
                    )

        if not items:
            return [], f"No downloadable update packages listed for {tid}."
        return items, f"Found {len(items)} update(s) for {game_name} ({tid})."

    def _fetch_ps4_manifest_items(
        self,
        pkg: ET.Element,
        man_url: str,
        tid: str,
        game_name: str,
        ver: str,
        region: Region,
    ) -> list[CatalogItem]:
        out: list[CatalogItem] = []
        try:
            resp = self.session.get(man_url, verify=False, timeout=self.timeout)
            resp.raise_for_status()
            data = json.loads(resp.content)
        except Exception:
            return out

        pieces = [
            SplitPiece(
                url=p["url"],
                offset=int(p["fileOffset"]),
                size=int(p["fileSize"]),
                sha1=p.get("hashValue", ""),
            )
            for p in data.get("pieces", [])
            if p.get("url")
        ]
        pieces.sort(key=lambda p: p.offset)
        if not pieces:
            return out

        total_size = int(data.get("originalFileSize", sum(p.size for p in pieces)))
        first_base = pieces[0].url.rsplit("/", 1)[-1]
        merged_name = re.sub(r"_0(\.pkg)$", r"\1", first_base, flags=re.IGNORECASE)

        # Optional delta patch
        delta_elem = pkg.find("delta_info_set")
        if delta_elem is not None and delta_elem.get("url"):
            d_url = delta_elem.get("url", "")
            d_size = int(delta_elem.get("size", "0") or 0)
            out.append(
                CatalogItem(
                    content_id=f"UP0000-{tid}_00-DELTA{ver.replace('.', '')}",
                    name=f"{game_name} [Delta Patch v{ver}]",
                    url=d_url,
                    content_type=ContentType.UPDATE,
                    region=region,
                    description=f"Official PS4 Delta Patch v{ver}",
                    size=d_size,
                    checksum="",
                    hash_algorithm=HashAlgorithm.NONE,
                    source="pysn_update",
                    console="PS4",
                    version=ver,
                    title_id=tid,
                )
            )

        out.append(
            CatalogItem(
                content_id=f"UP0000-{tid}_00-UPDATE{ver.replace('.', '')}",
                name=f"{game_name} [Update v{ver}] ({len(pieces)} part{'s' if len(pieces) != 1 else ''})",
                url=pieces[0].url,
                content_type=ContentType.UPDATE,
                region=region,
                description=f"Official PS4 Title Update v{ver} ({len(pieces)} split piece(s), auto-merges)",
                size=total_size,
                checksum="",
                hash_algorithm=HashAlgorithm.SHA1,
                source="pysn_update",
                console="PS4",
                version=ver,
                title_id=tid,
                split_pieces=pieces,
                filename_override=merged_name,
            )
        )
        return out

    def lookup_firmware(self, console: str = "PS3", locales: Optional[list[str]] = None) -> list[CatalogItem]:
        """Lookup official firmware PUP files across Sony regional update lists."""
        if console == "PS3":
            loc_list = locales or ["us", "eu", "jp", "uk", "au", "kr"]
            return self._lookup_ps3_firmware(loc_list)
        if console == "PS Vita":
            loc_list = locales or ["us", "eu", "jp", "uk"]
            return self._lookup_xml_firmware(console, loc_list)
        if console in ("PS4", "PS5"):
            loc_list = locales or ["us", "eu", "jp", "uk"]
            return self._lookup_xml_firmware(console, loc_list)
        return []

    def _lookup_ps3_firmware(self, locales: list[str]) -> list[CatalogItem]:
        def _fetch(loc: str) -> Optional[CatalogItem]:
            url = f"https://f{loc}01.ps3.update.playstation.net/update/ps3/list/{loc}/ps3-updatelist.txt"
            try:
                resp = self.session.get(url, verify=False, timeout=self.timeout)
                if resp.status_code != 200 or not resp.text.strip():
                    return None
                return self.parse_ps3_firmware_text(resp.text, loc)
            except Exception:
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            found = [item for item in pool.map(_fetch, locales) if item is not None]
        return found

    def parse_ps3_firmware_text(self, text: str, locale: str = "us") -> Optional[CatalogItem]:
        """Parse Sony's semicolon-delimited ps3-updatelist.txt."""
        ver = ""
        pup_url = ""
        region_code = locale.upper()
        for token in text.split(";"):
            t = token.strip()
            if "CompatibleSystemSoftwareVersion=" in t:
                ver = t.split("CompatibleSystemSoftwareVersion=", 1)[1][:4]
            elif t.startswith("# ") and len(t) >= 4:
                code = t[2:4].upper()
                region_code = "SA" if code == "SO" else code
            elif "UPDAT.PUP" in t and "CDN=" in t:
                pup_url = t.split("CDN=", 1)[1].strip()
            elif t.startswith("http") and "UPDAT.PUP" in t:
                pup_url = t

        if not pup_url:
            return None

        size = 0
        try:
            head = self.session.head(pup_url, verify=False, timeout=self.timeout)
            size = int(head.headers.get("Content-Length", "0") or 0)
        except Exception:
            pass

        return CatalogItem(
            content_id=f"PS3-OFW-{region_code}-{ver or 'LATEST'}",
            name=f"PlayStation 3 Official Firmware v{ver} ({region_code})",
            url=pup_url,
            content_type=ContentType.FIRMWARE,
            region=_LOCALE_TO_REGION.get(region_code, Region.UNKNOWN),
            description=f"Official Sony PS3 System Software v{ver} ({region_code}) — stages to PS3/UPDATE/PS3UPDAT.PUP",
            size=size,
            checksum="",
            hash_algorithm=HashAlgorithm.NONE,
            source="pysn_firmware",
            console="PS3",
            version=ver,
            title_id=region_code,
            filename_override="PS3UPDAT.PUP",
        )

    def _lookup_xml_firmware(self, console: str, locales: list[str]) -> list[CatalogItem]:
        def _fetch(loc: str) -> list[CatalogItem]:
            if console == "PS Vita":
                url = f"https://f{loc}01.psp2.update.playstation.net/update/psp2/list/{loc}/psp2-updatelist.xml"
            elif console == "PS4":
                url = f"https://f{loc}01.ps4.update.playstation.net/update/ps4/list/{loc}/ps4-updatelist.xml"
            else:
                url = f"http://f{loc}01.ps5.update.playstation.net/update/ps5/official/{_PS5_FW_OBF}/list/{loc}/updatelist.xml"
            try:
                resp = self.session.get(url, verify=False, timeout=self.timeout)
                if resp.status_code != 200 or not resp.content:
                    return []
                root = ET.fromstring(resp.content)
            except Exception:
                return []

            results: list[CatalogItem] = []
            region_elem = root.find(".//region")
            reg_id = (region_elem.get("id", loc) if region_elem is not None else loc).upper()
            ver = ""
            if console == "PS Vita":
                v_elem = root.find(".//version")
                ver = v_elem.get("label", "") if v_elem is not None else ""
            else:
                s_elem = root.find(".//system_pup")
                ver = s_elem.get("label", "") if s_elem is not None else ""

            for idx, img in enumerate(root.iter("image")):
                raw_text = "".join(img.itertext()).strip()
                m = re.search(r"https?://\S+?\.PUP", raw_text, flags=re.IGNORECASE)
                if not m:
                    continue
                pup_url = m.group(0)
                size = int(img.get("size", "0") or 0)
                kind = "Recovery" if idx == 1 else "Standard"
                results.append(
                    CatalogItem(
                        content_id=f"{console.replace(' ', '').upper()}-OFW-{reg_id}-{ver}-{idx}",
                        name=f"{console} Official Firmware v{ver} ({reg_id} {kind})",
                        url=pup_url,
                        content_type=ContentType.FIRMWARE,
                        region=_LOCALE_TO_REGION.get(reg_id, Region.UNKNOWN),
                        description=f"Official {console} {kind} Firmware v{ver} ({reg_id})",
                        size=size,
                        checksum="",
                        hash_algorithm=HashAlgorithm.NONE,
                        source="pysn_firmware",
                        console=console,
                        version=ver,
                        title_id=reg_id,
                    )
                )
            return results

        out: list[CatalogItem] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            for batch in pool.map(_fetch, locales):
                out.extend(batch)
        return out

    def scan_rpcs3_games_yml(self, yml_path: Path) -> tuple[list[CatalogItem], list[str]]:
        """Read RPCS3 games.yml and look up official PS3 updates for every Title ID."""
        if not yml_path.exists():
            return [], [f"games.yml not found at {yml_path}"]
        data = yaml.safe_load(yml_path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(data, dict):
            return [], ["games.yml is empty or invalid YAML."]

        title_ids = [str(k).strip().upper() for k in data.keys() if re.match(r"^[A-Z]{4}\d{5}$", str(k).strip().upper())]
        all_items: list[CatalogItem] = []
        logs: list[str] = []

        def _worker(tid: str) -> tuple[list[CatalogItem], str]:
            return self.lookup_title_updates(tid, console="PS3")

        with ThreadPoolExecutor(max_workers=6) as pool:
            for items, msg in pool.map(_worker, title_ids):
                all_items.extend(items)
                logs.append(msg)

        return all_items, logs
