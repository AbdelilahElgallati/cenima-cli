import logging
import re
import base64
import json
from urllib.parse import urlparse, urljoin
from bs4 import BeautifulSoup
from curl_cffi import requests

from .providers.base import StreamURL

logger = logging.getLogger(__name__)

# Hosts whose embed pages need their own extractor. The patterns below follow
# AutoFlix-CLI (https://github.com/PaulExplorer/autoflix-cli, GPL-3.0, the same
# licence as this project), which in turn credits ResolveURL and
# mediaflow-proxy; the Filemoon API flow comes from mediaflow-proxy too.
FILEMOON_HOSTS = ('filemoon',)
VOE_HOSTS = ('voe.', 'jeremyparticipantanything')
VIDMOLY_HOSTS = ('vidmoly',)
GENERIC_HOSTS = ('vidrift', 'netoda', 'streamhide', 'earnvids', 'lukvid', 'vidhide')

class ServerProcessor:
    """Universal multi-server video extractor supporting VidTube, UpDown, Mdiaload, BowFile, Ddownload, 1CloudFile, etc."""
    
    def __init__(self, session=None, referer=None):
        self.last_error = ""
        self.session = session or requests.Session(impersonate="chrome120")
        self.headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if referer:
            self.headers["Referer"] = referer
            self.headers["Origin"] = referer.rstrip('/')

    def _unpack(self, p, a, c, k):
        def to_base(n, b):
            if n == 0: return "0"
            digits = "0123456789abcdefghijklmnopqrstuvwxyz"
            result = ""
            while n:
                result = digits[n % b] + result
                n //= b
            return result

        for i in range(c - 1, -1, -1):
            if i < len(k) and k[i]:
                token = to_base(i, a)
                value = k[i]
                pattern = r'\b' + re.escape(token) + r'\b'
                p = re.sub(pattern, value, p)
        return p

    def _handle_vidtube_one(self, html, referer=None):
        packer_regex = r"return\s+p}\s*\(\s*(['\"])(.*?)\1\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(['\"])(.*?)\5\.split\(\s*['\"]\|['\"]\s*\)\s*\)"
        match = re.search(packer_regex, html, re.DOTALL)
        
        if not match:
            return None
            
        payload = match.group(2)
        radix = int(match.group(3))
        count = int(match.group(4))
        keywords = match.group(6).split('|')
        
        unpacked_code = self._unpack(payload, radix, count, keywords)
        
        mp4_regex = r"file\s*:\s*[\"'](https?://[^\"']+\.mp4[^\"']*)[\"']"
        m3u8_regex = r"file\s*:\s*[\"'](https?://[^\"']+\.m3u8[^\"']*)[\"']"
        
        if "gamescdn" in unpacked_code or (referer and "updown" in referer):
            ref_host = "https://updown.cam/"
        elif (referer and "uqload" in referer) or "uqload" in unpacked_code:
            ref_host = "https://uqload.net/"
        elif referer:
            ref_host = f"{urlparse(referer).scheme}://{urlparse(referer).netloc}/"
        else:
            ref_host = "https://down.vidtube.one/"

        vid_headers = {
            "Referer": ref_host,
            "User-Agent": self.headers.get("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        }

        mp4_match = re.search(mp4_regex, unpacked_code)
        if mp4_match:
            return StreamURL(mp4_match.group(1), referer=ref_host, headers=vid_headers)
            
        m3u8_match = re.search(m3u8_regex, unpacked_code)
        if m3u8_match:
            return StreamURL(m3u8_match.group(1), referer=ref_host, headers=vid_headers)
            
        return None

    def _extract_file_code(self, url: str) -> str:
        try:
            parsed = urlparse(url)
            path = parsed.path
            match = re.search(r"/(?:embed-|d/|v/)?([a-zA-Z0-9]{8,32})(?:_[a-z0-9]+)?(?:\.html)?", path)
            if match:
                return match.group(1)
            return None
        except Exception:
            return None

    # --- Generic embed extraction (AutoFlix common.py patterns) ---

    def _unpack_all(self, html):
        """Raw page plus every Dean Edwards packed block, unpacked."""
        parts = [html]
        packer_regex = r"return\s+p}\s*\(\s*(['\"])(.*?)\1\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(['\"])(.*?)\5\.split\(\s*['\"]\|['\"]\s*\)\s*\)"
        for match in re.finditer(packer_regex, html, re.DOTALL):
            try:
                parts.append(self._unpack(match.group(2), int(match.group(3)),
                                          int(match.group(4)), match.group(6).split('|')))
            except Exception:
                continue
        return "\n".join(parts)

    @staticmethod
    def _hls_in(text, base_url):
        for name in (r'master\.txt', r'master\.m3u8', r'\.m3u8'):
            match = re.search(r"(https?://[^\"'\\\s<>]*" + name + r"[^\"'\\\s<>]*)", text)
            if match:
                return urljoin(base_url, match.group(1))
        return None

    @staticmethod
    def _mp4_in(text, base_url):
        match = re.search(r"(https?://[^\"'\\\s<>]*\.(?:mp4|webm|m4v|mov)[^\"'\\\s<>]*)", text)
        return urljoin(base_url, match.group(1)) if match else None

    def _generic_in(self, text, base_url):
        """Best direct link in a page: streamhide links, jwplayer, HLS, then MP4."""
        match = re.search(r"links\s*=\s*(\{[^;]*\})", text)
        if match:
            try:
                links = json.loads(match.group(1).replace("\\/", "/"))
            except (ValueError, TypeError):
                links = {}
            if isinstance(links, dict):
                for key in ('hls4', 'hls3', 'hls2'):
                    if links.get(key):
                        return urljoin(base_url, str(links[key]).strip())
        match = re.search(r"sources\s*:\s*\[\s*\{\s*file\s*:\s*[\"']([^\"']+)[\"']", text)
        if match:
            return urljoin(base_url, match.group(1).strip())
        return self._hls_in(text, base_url) or self._mp4_in(text, base_url)

    def _extract_generic(self, url, headers, referer=None, depth=3):
        """Fetch an embed page and pull its direct link out; follow one iframe hop."""
        page_headers = dict(headers)
        if referer:
            page_headers['Referer'] = referer
        try:
            resp = self.session.get(url, headers=page_headers, timeout=10)
        except Exception as exc:
            logger.debug("Generic embed fetch failed for %s: %s", url, exc)
            self.last_error = f'{type(exc).__name__}: {exc}'
            return None
        if resp.status_code != 200 or not resp.text:
            self.last_error = f'HTTP {resp.status_code} while opening the embed page.'
            return None
        page_url = str(resp.url or url)
        direct = self._generic_in(self._unpack_all(resp.text), page_url)
        if direct:
            return StreamURL(direct, referer=page_url,
                             headers={'Referer': page_url,
                                      'User-Agent': page_headers.get('User-Agent', self.headers.get('User-Agent', ''))})
        if depth > 0:
            soup = BeautifulSoup(resp.text, 'html.parser')
            frame = soup.find('iframe', src=True)
            if frame:
                nested = urljoin(page_url, frame['src'])
                if nested != page_url:
                    return self._extract_generic(nested, page_headers, referer=page_url, depth=depth - 1)
        self.last_error = 'The embed page did not contain a direct media link.'
        return None

    def _extract_vidmoly(self, url, headers):
        """Vidmoly answers an iframe-style request with the link in the page."""
        page_headers = {k: v for k, v in headers.items() if k.lower() != 'referer'}
        page_headers.update({'Sec-Fetch-Dest': 'iframe', 'Sec-Fetch-Mode': 'navigate',
                             'Sec-Fetch-Site': 'cross-site', 'Upgrade-Insecure-Requests': '1'})
        try:
            resp = self.session.get(url, headers=page_headers, timeout=10)
        except Exception as exc:
            logger.debug("Vidmoly fetch failed for %s: %s", url, exc)
            self.last_error = f'{type(exc).__name__}: {exc}'
            return None
        if resp.status_code != 200:
            self.last_error = f'HTTP {resp.status_code} while opening the embed page.'
            return None
        direct = self._hls_in(resp.text, str(resp.url or url)) or self._generic_in(resp.text, str(resp.url or url))
        if direct:
            return StreamURL(direct, referer=str(resp.url or url),
                             headers={'Referer': str(resp.url or url),
                                      'User-Agent': page_headers.get('User-Agent', self.headers.get('User-Agent', ''))})
        self.last_error = 'The embed page did not contain a direct media link.'
        return None

    # --- Filemoon (mediaflow-proxy flow, via AutoFlix) ---

    @staticmethod
    def _filemoon_b64url(data):
        padded = str(data).replace('-', '+').replace('_', '/')
        padded += '=' * (-len(padded) % 4)
        return base64.b64decode(padded)

    @classmethod
    def _filemoon_select(cls, playback, key_parts):
        """Version "n" (1..20) uses parts [n, 31-n]; anything else uses all parts."""
        try:
            index = int(str(playback.get('version', '')).strip())
        except (TypeError, ValueError):
            return key_parts
        if not 1 <= index <= 20:
            return key_parts
        wanted = (index, 31 - index)
        if any(i < 1 or i > len(key_parts) for i in wanted):
            return key_parts
        selected = [key_parts[i - 1] for i in wanted]
        return selected if all(isinstance(p, str) and p for p in selected) else key_parts

    def _extract_filemoon(self, url, headers):
        parsed = urlparse(url)
        code = parsed.path.rstrip('/').split('/')[-1] or ''
        if not code or code in ('e', 'd', 'embed'):
            return self._extract_generic(url, headers, referer=url)
        api_url = f'{parsed.scheme}://{parsed.netloc}/api/videos/{code}'
        api_headers = dict(headers)
        api_headers.setdefault('Referer', url)
        try:
            resp = self.session.get(api_url, headers=api_headers, timeout=10)
            if resp.status_code in (404, 410):
                self.last_error = 'This video is no longer available on its server.'
                return None
            if resp.status_code != 200:
                self.last_error = f'HTTP {resp.status_code} while opening the embed page.'
                return None
            data = resp.json()
        except Exception as exc:
            logger.debug("Filemoon API failed for %s: %s", url, exc)
            self.last_error = f'{type(exc).__name__}: {exc}'
            return None
        if isinstance(data, dict) and data.get('error'):
            self.last_error = 'This video is no longer available on its server.'
            return None
        playback = (data.get('playback') or {}) if isinstance(data, dict) else {}
        key_parts = playback.get('key_parts') or []
        if not key_parts or not playback.get('payload') or not playback.get('iv'):
            return self._extract_generic(url, headers, referer=url)
        try:
            from Crypto.Cipher import AES
        except ImportError:
            self.last_error = ('Filemoon needs the pycryptodome package to open its links. '
                               'Install the download extra: pip install "cenima-cli[download]"')
            return None
        try:
            parts = [p for p in self._filemoon_select(playback, key_parts) if isinstance(p, str) and p]
            key = b''.join(self._filemoon_b64url(p) for p in parts)
            iv = self._filemoon_b64url(playback['iv'])
            payload = self._filemoon_b64url(playback['payload'])
            cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
            video = json.loads(cipher.decrypt_and_verify(payload[:-16], payload[-16:]).decode('utf-8'))
        except Exception as exc:
            logger.debug("Filemoon decrypt failed for %s: %s", url, exc)
            self.last_error = 'The Filemoon link could not be read.'
            return None
        sources = video.get('sources') or []
        for wanted in ('application/vnd.apple.mpegurl', None):
            for source in sources:
                if isinstance(source, dict) and source.get('url') and (
                        wanted is None or source.get('mime_type') == wanted):
                    return StreamURL(source['url'], referer=url,
                                     headers={'Referer': url, 'User-Agent': headers.get('User-Agent', self.headers.get('User-Agent', ''))})
        self.last_error = 'The embed page did not contain a direct media link.'
        return None

    # --- Voe (ResolveURL decode, via AutoFlix) ---

    @staticmethod
    def _voe_b64decode(data):
        data = str(data).strip()
        data += '=' * (-len(data) % 4)
        return base64.b64decode(data).decode('utf-8')

    @classmethod
    def _voe_decode(cls, ct, luts):
        lut = [''.join(('\\' + x) if x in '.*+?^${}()|[]\\' else x for x in i)
               for i in luts[2:-2].split("','")]
        txt = ''
        for ch in ct:
            x = ord(ch)
            if 64 < x < 91:
                x = (x - 52) % 26 + 65
            elif 96 < x < 123:
                x = (x - 84) % 26 + 97
            txt += chr(x)
        for pattern in lut:
            txt = re.sub(pattern, '', txt)
        decoded = cls._voe_b64decode(txt)
        txt = ''.join(chr(ord(c) - 3) for c in decoded)
        return json.loads(cls._voe_b64decode(txt[::-1]))

    def _extract_voe(self, url, headers):
        page_url, html = url, ''
        try:
            for _ in range(3):
                resp = self.session.get(page_url, headers=headers, timeout=10)
                if resp.status_code != 200:
                    self.last_error = f'HTTP {resp.status_code} while opening the embed page.'
                    return None
                html = resp.text
                page_url = str(resp.url or page_url)
                hop = re.search(r"window\.location\.href\s*=\s*'([^']+)", html)
                if not hop:
                    break
                page_url = hop.group(1)
        except Exception as exc:
            logger.debug("Voe fetch failed for %s: %s", url, exc)
            self.last_error = f'{type(exc).__name__}: {exc}'
            return None
        match = re.search(r'json">\s*\[\s*"([^"]+)"', html)
        if not match:
            direct = self._generic_in(html, page_url)
            if direct:
                return StreamURL(direct, referer=page_url,
                                 headers={'Referer': page_url, 'User-Agent': headers.get('User-Agent', self.headers.get('User-Agent', ''))})
            self.last_error = 'The embed page did not contain a direct media link.'
            return None
        ct = match.group(1)
        page_host = urlparse(page_url).netloc
        following = re.search(r'</script>\s*<script[^>]*\bsrc="([^"]+)', html[match.end():match.end() + 500])
        srcs = [m.group(1) for m in re.finditer(r'<script[^>]*\bsrc="([^"]+)', html)]
        ordered = ([following.group(1)] if following else []) + srcs
        candidates = []
        for src in ordered:
            js_url = urljoin(page_url, src)
            if urlparse(js_url).netloc == page_host and js_url not in candidates:
                candidates.append(js_url)
        candidates.sort(key=lambda u: 0 if 'loader' in urlparse(u).path else 1)
        data = None
        for js_url in candidates:
            try:
                js_resp = self.session.get(js_url, headers=headers, timeout=10)
            except Exception:
                continue
            if js_resp.status_code != 200:
                continue
            lut = re.search(r"(\[(?:'\W{2}'[,\]]){1,9})", js_resp.text)
            if not lut:
                continue
            try:
                decoded = self._voe_decode(ct, lut.group(1))
            except Exception:
                continue
            if isinstance(decoded, dict) and (decoded.get('source') or decoded.get('file')
                                              or decoded.get('direct_access_url') or decoded.get('fallback')):
                data = decoded
                break
        if data is None:
            self.last_error = 'The embed page did not contain a direct media link.'
            return None
        stream = data.get('source') or None
        if not stream and isinstance(data.get('fallback'), list) and data['fallback']:
            first = data['fallback'][0]
            if isinstance(first, dict):
                stream = first.get('file')
        stream = stream or data.get('file') or data.get('direct_access_url')
        if not stream:
            self.last_error = 'The embed page did not contain a direct media link.'
            return None
        return StreamURL(stream, referer=page_url,
                         headers={'Referer': page_url, 'User-Agent': headers.get('User-Agent', self.headers.get('User-Agent', ''))})

    @staticmethod
    def _quality_order(preferred):
        """Best first, or the nearest quality not above the preference, then the next higher."""
        offered = [('_x', 1080), ('_h', 720), ('_n', 480), ('_l', 240)]
        match = re.fullmatch(r'(\d+)p', preferred or '')
        if match:
            wanted = int(match[1])
            offered.sort(key=lambda entry: (entry[1] > wanted, abs(entry[1] - wanted)))
        return offered

    def _handle_vidtube_pro(self, target_url, html, req_headers, quality='best'):
        soup = BeautifulSoup(html, "html.parser")
        
        next_path, height = None, None
        links = soup.find_all('a', href=True)
        
        for suffix, offered in self._quality_order(quality):
            for link in links:
                href = link['href']
                if href.endswith(suffix):
                    next_path, height = href, offered
                    break
            if next_path:
                break
                
        if not next_path:
            path_only = urlparse(target_url).path
            for link in links:
                href = link['href']
                if '/d/' in href and href != path_only:
                    next_path = href
                    break
        
        if not next_path:
            self.last_error = 'No supported download quality link was present on the server page.'
            return None
            
        next_url = urljoin(target_url, next_path)
        
        try:
            resp = self.session.get(next_url, headers=req_headers, timeout=10)
            if resp.status_code != 200:
                self.last_error = f'HTTP {resp.status_code} while resolving download quality.'
                return None
            html2 = resp.text
        except Exception as exc:
            logger.debug("VidTube Pro fetch failed for %s: %s", next_url, exc)
            self.last_error = f'{type(exc).__name__}: {exc}'
            return None
        
        soup2 = BeautifulSoup(html2, "html.parser")
        btn = (soup2.select_one('a.btn.btn-gradient.submit-btn') or 
               soup2.select_one('a.submit-btn') or 
               soup2.select_one('a.btn-gradient') or
               soup2.select_one('a[href*=".mp4"]'))

        vid_headers = {
            "Referer": next_url or "https://down.vidtube.one/",
            "User-Agent": req_headers.get("User-Agent", self.headers.get("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"))
        }

        if btn and btn.get('href'):
            direct = urljoin(next_url, btn['href'])
            return StreamURL(direct, referer=next_url or "https://down.vidtube.one/", headers=vid_headers, height=height)
        
        mp4_regex = r"[\"'](https?://[^\"']+\.mp4[^\"']*)[\"']"
        match = re.search(mp4_regex, html2)
        if match:
            direct = urljoin(next_url, match.group(1))
            return StreamURL(direct, referer=next_url or "https://down.vidtube.one/", headers=vid_headers, height=height)
            
        self.last_error = 'The download page did not contain a direct media link.'
        return None

    def _vidtube_pages(self, url):
        """Download pages that list every quality of one VidTube file."""
        code, hostname = self._extract_file_code(url), urlparse(url).hostname or ""
        return [] if not code else [f"https://down.vidtube.one/d/{code}.html",
                                    f"https://{hostname}/d/{code}.html",
                                    f"https://{hostname}/d/{code}"]

    def list_qualities(self, url: str, referer: str = None) -> list:
        """[(height, size text)] offered by a VidTube page, best first; empty when it cannot be read."""
        headers = {**self.headers, **({"Referer": referer} if referer else {})}
        heights = dict(self._quality_order('best'))
        for page in dict.fromkeys(self._vidtube_pages(url or "")):
            try:
                response = self.session.get(page, headers=headers, timeout=8)
            except Exception as exc:
                logger.debug("Quality list failed for %s: %s", page, exc)
                continue
            if response.status_code != 200:
                continue
            found = {}
            for link in BeautifulSoup(response.text, "html.parser").find_all('a', href=True):
                height = heights.get(link['href'][-2:])
                if height and height not in found:
                    size = re.search(r'(\d+(?:\.\d+)?)\s*([KMG]B)', link.get_text(' ', strip=True), re.I)
                    found[height] = f'{size[1]} {size[2].upper()}' if size else ''
            if found:
                return sorted(found.items(), reverse=True)
        return []

    def extract_xfilesharing(self, url: str, referer: str = None) -> str:
        """Fast browserless 2/3-step extractor for UpDown, Mdiaload, BowFile, Ddownload, 1CloudFile, etc."""
        headers = self.headers.copy()
        headers["Referer"] = referer or url
        headers["Origin"] = urlparse(url).scheme + "://" + urlparse(url).netloc
        
        try:
            # Step 1: GET page
            resp1 = self.session.get(url, headers=headers, timeout=10)
            if resp1.status_code != 200:
                return None
                
            soup1 = BeautifulSoup(resp1.text, 'html.parser')
            form1 = soup1.find('form')
            if not form1:
                for a in soup1.find_all('a', href=True):
                    if '.mp4' in a['href']:
                        direct = urljoin(str(resp1.url or url), a['href'])
                        if urlparse(direct).scheme in ('http', 'https'):
                            return StreamURL(direct, referer=url, headers={'Referer': url, 'User-Agent': headers['User-Agent']})
                return None
                
            data1 = {inp.get('name'): inp.get('value', '') for inp in form1.find_all('input') if inp.get('name')}
            
            # Step 2: POST form 1
            resp2 = self.session.post(url, data=data1, headers=headers, timeout=10)
            if resp2.status_code != 200:
                return None
                
            soup2 = BeautifulSoup(resp2.text, 'html.parser')
            form2 = soup2.find('form')
            if not form2:
                for a in soup2.find_all('a', href=True):
                    if '.mp4' in a['href']:
                        direct = urljoin(str(resp2.url or url), a['href'])
                        if urlparse(direct).scheme in ('http', 'https'):
                            return StreamURL(direct, referer=url, headers={'Referer': url, 'User-Agent': headers['User-Agent']})
                return None
                
            data2 = {inp.get('name'): inp.get('value', '') for inp in form2.find_all('input') if inp.get('name')}
            if 'method_premium' in data2:
                del data2['method_premium']
                
            ref_host = f"https://{urlparse(url).hostname}/" if urlparse(url).hostname else "https://updown.cam/"
            x_headers = {
                "Referer": ref_host,
                "User-Agent": headers.get("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
            }

            # Step 3: POST form 2 with allow_redirects=False to catch 302 location header instantly!
            resp3 = self.session.post(url, data=data2, headers=headers, allow_redirects=False, timeout=10)
            
            if resp3.status_code in (301, 302, 303, 307) and 'Location' in resp3.headers:
                loc = urljoin(str(resp3.url or url), resp3.headers['Location'])
                if urlparse(loc).scheme in ('http', 'https'):
                    return StreamURL(loc, referer=ref_host, headers=x_headers)
                self.last_error = 'Server redirected to an unsupported URL scheme.'
                return None
                
            if resp3.status_code == 200:
                soup3 = BeautifulSoup(resp3.text, 'html.parser')
                for a in soup3.find_all('a', href=True):
                    if '.mp4' in a['href'] or 'gamescdn' in a['href']:
                        direct = urljoin(str(resp3.url or url), a['href'])
                        if urlparse(direct).scheme in ('http', 'https'):
                            return StreamURL(direct, referer=ref_host, headers=x_headers)
                        
                mp4_match = re.search(r"[\"'](https?://[^\"']+\.mp4[^\"']*)[\"']", resp3.text)
                if mp4_match:
                    return StreamURL(mp4_match.group(1), referer=ref_host, headers=x_headers)
                        
            return None
        except Exception as exc:
            logger.debug("XFileSharing extraction failed for %s: %s", url, exc)
            self.last_error = f'{type(exc).__name__}: {exc}'
            return None

    def extract(self, url: str, referer: str = None, quality: str = 'best') -> str:
        """Universal entrypoint: detects server type and routes to optimal extractor."""
        if not url:
            return None

        headers = self.headers.copy()
        if referer:
            headers["Referer"] = referer
            headers["Origin"] = referer.rstrip('/')

        hostname = urlparse(url).hostname or ""

        # Dedicated embed hosts first: their pages are not packed-player pages,
        # and the generic fast-path below must not spend (and misreport) a try.
        if any(h in hostname for h in FILEMOON_HOSTS):
            return self._extract_filemoon(url, headers)
        if any(h in hostname for h in VOE_HOSTS):
            return self._extract_voe(url, headers)
        if any(h in hostname for h in VIDMOLY_HOSTS):
            return self._extract_vidmoly(url, headers)
        if any(h in hostname for h in GENERIC_HOSTS):
            return self._extract_generic(url, headers, referer=referer or url)

        # Fast path for embed player pages with packed JS (UpDown Embed, VidTube Embed, etc.)
        if 'embed' in url.lower() or '/e/' in url.lower():
            try:
                resp = self.session.get(url, headers=headers, timeout=10)
                if resp.status_code == 200:
                    unpacked = self._handle_vidtube_one(resp.text, referer=url)
                    if unpacked:
                        return unpacked
            except Exception as exc:
                logger.debug("Embed extraction failed for %s: %s", url, exc)
                self.last_error = f'{type(exc).__name__}: {exc}'
                pass

        # Fast path for UpDown (Server #2): try /embed-<code>.html (1 GET) before 3-step XFileSharing POST
        if any(h in hostname for h in ['updown.cam', 'okstream']):
            if 'embed' not in url.lower() and '/e/' not in url.lower():
                file_code = self._extract_file_code(url)
                if file_code:
                    embed_url = f"https://{hostname}/embed-{file_code}.html"
                    try:
                        resp = self.session.get(embed_url, headers=headers, timeout=10)
                        if resp.status_code == 200:
                            unpacked = self._handle_vidtube_one(resp.text, referer=embed_url)
                            if unpacked:
                                return unpacked
                    except Exception as exc:
                        logger.debug("Embed fast-path failed for %s: %s", embed_url, exc)

        # UpDown, Mdiaload, BowFile, Ddownload, 1CloudFile, Nitroflare (XFileSharing servers)
        if any(h in hostname for h in ['updown.cam', 'mdiaload', 'bowfile', 'ddownload', '1cloudfile', 'nitroflare']):
            return self.extract_xfilesharing(url, referer=referer)

        # VidTube servers
        if any(h in hostname for h in ['vidtube', 'serv-stream', 'cdn-video']):
            download_urls = self._vidtube_pages(url)
            if download_urls:
                for dl_url in download_urls:
                    try:
                        dl_resp = self.session.get(dl_url, headers=headers, timeout=10)
                        if dl_resp.status_code == 200:
                            direct_url = self._handle_vidtube_pro(dl_url, dl_resp.text, headers, quality)
                            if direct_url:
                                return direct_url
                    except Exception as exc:
                        logger.debug("VidTube download page failed for %s: %s", dl_url, exc)
                        self.last_error = f'{type(exc).__name__}: {exc}'
                        continue

            try:
                resp = self.session.get(url, headers=headers, timeout=10)
                if resp.status_code == 200:
                    pro_url = self._handle_vidtube_pro(url, resp.text, headers, quality)
                    if pro_url: return pro_url
                    return self._handle_vidtube_one(resp.text, referer=url)
            except Exception as exc:
                logger.debug("VidTube fallback extraction failed for %s: %s", url, exc)
                self.last_error = f'{type(exc).__name__}: {exc}'
                pass

        # Generic XFileSharing fallback
        return self.extract_xfilesharing(url, referer=referer)

# Backwards compatibility alias
VidTubeProcessor = ServerProcessor
