"""Unit tests for PySN official update XML, HMAC URL signing, and PS3 firmware parsing."""

import xml.etree.ElementTree as ET

from pkgi_pc.models import ContentType, HashAlgorithm, Region
from pkgi_pc.pysn_client import PySNClient


def test_pysn_url_signing():
    client = PySNClient()
    ps3_url = client.build_update_xml_url("BCUS98114", "PS3")
    assert ps3_url == "https://a0.ww.np.dl.playstation.net/tpl/np/BCUS98114/BCUS98114-ver.xml"

    ps4_url = client.build_update_xml_url("CUSA00419", "PS4")
    assert ps4_url.startswith("https://gs-sec.ww.np.dl.playstation.net/plo/np/CUSA00419/")
    assert ps4_url.endswith("/CUSA00419-ver.xml")

    vita_url = client.build_update_xml_url("PCSA00017", "PS Vita")
    assert vita_url.startswith("https://gs-sec.ww.np.dl.playstation.net/pl/np/PCSA00017/")


def test_parse_ps3_update_xml_with_drm_free():
    xml_data = """<?xml version="1.0" encoding="UTF-8"?>
    <titlepatch status="alive" titleid="BCUS98114">
      <tag name="BCUS98114_T10" popup="true" signoff="true">
        <package version="01.05" size="104857600" sha1sum="0123456789abcdef0123456789abcdef01234567"
                 url="http://b0.ww.np.dl.playstation.net/tppkg/np/BCUS98114/UP9000-BCUS98114_00-PATCH0105.pkg"
                 ps3_system_ver="03.5000">
          <paramsfo>
            <TITLE>Gran Turismo 5</TITLE>
          </paramsfo>
          <url version="01.05" size="512000" sha1sum="fedcba9876543210fedcba9876543210fedcba98"
               url="http://b0.ww.np.dl.playstation.net/tppkg/np/BCUS98114/DRM_FREE_0105.pkg"/>
        </package>
      </tag>
    </titlepatch>"""
    root = ET.fromstring(xml_data)
    client = PySNClient()
    items, msg = client.parse_update_xml(root, "BCUS98114", "PS3")

    assert len(items) == 2
    assert "Gran Turismo 5" in msg
    std, drm = items
    assert std.content_type == ContentType.UPDATE
    assert std.hash_algorithm == HashAlgorithm.PS3_PKG_SHA1
    assert std.region == Region.USA
    assert std.version == "01.05"
    assert drm.source == "pysn_drm_free"
    assert drm.suggested_filename().startswith("DRM-Free_")


def test_parse_ps3_firmware_text():
    sample_txt = (
        "# US\n"
        "Dest=84;ImageVersion=0000c869;SystemSoftwareVersion=4.9100;"
        "CDN=http://dus01.ps3.update.playstation.net/update/ps3/image/us/2024_0227/PS3UPDAT.PUP;"
        "CDN_Timeout=30;CompatibleSystemSoftwareVersion=4.9100;"
    )
    client = PySNClient()
    client.session.head = lambda *a, **kw: type("R", (), {"headers": {"Content-Length": "204800000"}})()
    item = client.parse_ps3_firmware_text(sample_txt, "us")
    assert item is not None
    assert item.content_type == ContentType.FIRMWARE
    assert item.version == "4.91"
    assert item.region == Region.USA
    assert item.suggested_filename() == "PS3UPDAT.PUP"
    assert item.size == 204800000
