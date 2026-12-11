"""Bounded document extraction subprocess. No network, job evaluation or Telegram."""
import io
import json
from pathlib import Path
import sys
import zipfile
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).parent / '.cv-vendor'))
MAX_TEXT = 200000


class ExtractionError(Exception):
    def __init__(self, code):
        self.code = code


def extract(data, suffix):
    if len(data) > 204800:
        raise ExtractionError('too_large')
    if suffix == '.pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ExtractionError('encrypted')
        if len(reader.pages) > 20:
            raise ExtractionError('too_complex')
        parts = []
        for page in reader.pages:
            stream = page.get_contents()
            if stream and len(stream.get_data()) > 8000000:
                raise ExtractionError('too_complex')
            parts.append(page.extract_text() or '')
            if sum(map(len, parts)) > MAX_TEXT:
                raise ExtractionError('too_complex')
        text = '\n'.join(parts)
    elif suffix == '.docx':
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 8000000:
                raise ExtractionError('too_complex')
            info = archive.getinfo('word/document.xml')
            if info.file_size > 2000000:
                raise ExtractionError('too_complex')
            root = ET.fromstring(archive.read(info))
            text = '\n'.join(''.join(p.itertext()) for p in root.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p'))
    else:
        raise ExtractionError('unsupported')
    if len(text.strip()) < 80:
        raise ExtractionError('no_text')
    if len(text) > MAX_TEXT:
        raise ExtractionError('too_complex')
    return text


def main():
    try:
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
            resource.setrlimit(resource.RLIMIT_DATA, (512 * 1024 * 1024, 512 * 1024 * 1024))
        except (ImportError, OSError, ValueError):
            pass
        path = Path(sys.argv[1])
        print(json.dumps(dict(raw_text=extract(path.read_bytes(), path.suffix.lower())), ensure_ascii=True))
    except ExtractionError as error:
        print(json.dumps(dict(error=error.code)))
        return 2
    except Exception:
        print(json.dumps(dict(error='unreadable')))
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
