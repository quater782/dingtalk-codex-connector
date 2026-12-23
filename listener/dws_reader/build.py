"""Build the optional reader with Go 1.26.7 windows/amd64. No account required."""
from pathlib import Path
import io
import os
import subprocess
import sys
import tempfile
import zipfile

UPSTREAM = '94040e17038a6b5192bb4c97e52850529875e3e7'


def build(repo, output, go='go'):
    env = dict(os.environ, CGO_ENABLED='0', GOWORK='off', GOENV='off', GOTOOLCHAIN='local', GOFLAGS='-mod=readonly')
    if subprocess.check_output([go, 'version'], env=env, timeout=60).strip()!=b'go version go1.26.7 windows/amd64':
        raise ValueError('Requires Go 1.26.7 windows/amd64')
    data = subprocess.check_output(['git', '-C', repo, 'archive', '--format=zip', UPSTREAM], timeout=150)
    with tempfile.TemporaryDirectory() as work:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            z.extractall(work)
        base = Path(__file__).resolve().parent
        for src in base.rglob('*.go'):
            dest = Path(work)/src.relative_to(base)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('xb') as f:
                f.write(src.read_bytes().replace(b'\r\n', b'\n'))
        subprocess.run([go, 'build', '-trimpath', '-p', '3', '-buildvcs=false', '-o',
                        Path(output).resolve(), './cmd/twinreader'], cwd=work, env=env, timeout=1080, check=True)


if __name__=='__main__':
    build(*sys.argv[1:])
