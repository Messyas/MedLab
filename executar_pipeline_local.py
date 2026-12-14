"""Mantém a máquina ativa e executa a exportação assim que a GPU terminar."""

import argparse
import ctypes
import subprocess
import sys
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent
LOGS = ROOT / 'data/logs'
RESULT = ROOT / 'data/runs_v3/medlab_g3_full_local_v3/resultado_local'


def start(log_name, python, script, *args):
    with (LOGS / f'{log_name}.out.log').open('ab') as out, (LOGS / f'{log_name}.err.log').open('ab') as err:
        return subprocess.Popen([str(python), '-X', 'utf8', '-u', script, *args], cwd=ROOT,
                                stdout=out, stderr=err)


def main(pid):
    if (RESULT / 'final' / 'resumo.json').exists():
        print(f'Resultado já publicado em {RESULT / "final"}', flush=True)
        return
    power = ctypes.windll.kernel32.SetThreadExecutionState if sys.platform == 'win32' else None
    if power and not power(0x80000001):
        print('O Windows não confirmou a prevenção de suspensão por inatividade.', flush=True)
    try:
        gpu = None
        if pid:
            try:
                process = psutil.Process(pid)
                if 'pontuar_corpus_gpu.py' in process.cmdline():
                    gpu = process
            except psutil.NoSuchProcess:
                pass
        if gpu is None:
            gpu = start('pontuar_gpu_final', ROOT / '.venv-gpu/Scripts/python.exe', 'pontuar_corpus_gpu.py', '--once')
        print(f'Classificação GPU PID {gpu.pid}', flush=True)
        if not (RESULT / 'previa' / 'resumo.json').is_file():
            preview = start('corpus_previa', sys.executable, 'finalizar_corpus_local.py', '--previa')
            print(f'Prévia PID {preview.pid}', flush=True)
            if preview.wait():
                print('A prévia falhou. Verifique corpus_previa.err.log.', flush=True)
        exit_code = gpu.wait()
        if exit_code not in (None, 0):
            raise RuntimeError(f'A GPU terminou com código {exit_code}. Verifique pontuar_gpu_final.err.log.')
        print('Classificação encerrada. Iniciando verificação e exportação completa.', flush=True)
        export = start('corpus_final', sys.executable, 'finalizar_corpus_local.py')
        if export.wait():
            raise RuntimeError('A exportação falhou. Verifique corpus_final.err.log.')
        print(f'Pipeline concluído. Resultado em {RESULT / "final"}', flush=True)
    finally:
        if power:
            power(0x80000000)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gpu-pid', type=int, help='acompanha a classificação já em execução')
    main(parser.parse_args().gpu_pid)
