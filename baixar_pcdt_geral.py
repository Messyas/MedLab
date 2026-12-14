"""Baixa os links da primeira coluna da tabela oficial de PCDTs."""
import csv
import hashlib
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

INDEX = 'https://www.gov.br/conitec/pt-br/assuntos/avaliacao-de-tecnologias-em-saude/protocolos-clinicos-e-diretrizes-terapeuticas/pcdt'
DEST = Path('data/pcdt_geral')
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; PCDT-research-collection/1.0)'}


def safe_name(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', s)
    return re.sub(r'\s+', ' ', s).strip(' .')[:140]


def download(item):
    number, title, url = item
    letter = unicodedata.normalize('NFKD', title[0]).encode('ascii', 'ignore').decode().upper() or '_'
    path = DEST / letter / f'{number:03d} - {safe_name(title)}.pdf'
    path.parent.mkdir(parents=True, exist_ok=True)
    result = {'ordem': number, 'titulo': title, 'url': url, 'arquivo': str(path), 'status': '', 'bytes': '', 'sha256': '', 'url_final': '', 'detalhe': ''}
    for attempt in range(3):
        tmp = path.with_suffix('.pdf.part')
        try:
            if path.exists() and path.stat().st_size > 5:
                data = path.read_bytes()
                if data.startswith(b'%PDF-'):
                    result.update(status='existente', bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                    return result
            with requests.get(url, headers=HEADERS, timeout=(20, 120), stream=True) as response:
                response.raise_for_status()
                result['url_final'] = response.url
                h = hashlib.sha256()
                size = 0
                with tmp.open('wb') as f:
                    for chunk in response.iter_content(65536):
                        if chunk:
                            size += len(chunk)
                            if size > 150 * 1024 * 1024:
                                raise ValueError('arquivo maior que 150 MiB')
                            h.update(chunk)
                            f.write(chunk)
                with tmp.open('rb') as f:
                    if f.read(5) != b'%PDF-':
                        raise ValueError(f'resposta não é PDF; tipo {response.headers.get("content-type")}')
                tmp.replace(path)
                result.update(status='baixado', bytes=size, sha256=h.hexdigest())
                return result
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            result['detalhe'] = f'{type(exc).__name__}: {exc}'
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    result['status'] = 'falha'
    return result


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    response = requests.get(INDEX, headers=HEADERS, timeout=60)
    response.raise_for_status()
    soup = BeautifulSoup(response.content, 'html.parser', from_encoding='utf-8')
    table = soup.select_one('#content-core table') or soup.select_one('main table') or soup.select_one('table')
    if table is None:
        raise RuntimeError('Tabela não encontrada')
    items = []
    for row in table.select('tr'):
        cells = row.find_all(['td', 'th'], recursive=False)
        if not cells:
            continue
        for link in cells[0].select('a[href]'):
            title = link.get_text(' ', strip=True)
            if title:
                items.append((len(items) + 1, title, urljoin(INDEX, link['href'])))
    if not items:
        raise RuntimeError('Nenhum link encontrado na primeira coluna')
    print(f'Encontrados {len(items)} links', flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in as_completed([pool.submit(download, item) for item in items]):
            result = future.result()
            results.append(result)
            print(f"{len(results)}/{len(items)} {result['status']}: {result['titulo']} {result['detalhe']}", flush=True)
    results.sort(key=lambda x: x['ordem'])
    with (DEST / 'inventario.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=results[0].keys())
        writer.writeheader()
        writer.writerows(results)
    print(f"Concluído: {sum(r['status'] != 'falha' for r in results)} PDFs; {sum(r['status'] == 'falha' for r in results)} falhas", flush=True)


if __name__ == '__main__':
    main()
