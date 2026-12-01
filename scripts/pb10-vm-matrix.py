"""Automate PB-10 checkpoints using the existing local PB-08 KVM controllers.

Controller directory holds disposable VM disks and private SSH material; neither
that directory nor guest data is an output artifact. Only the printed summary
and the source manifest may be published for independent review.
"""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
WINDOWS_POINTS = ("before-source-fence", "after-source-fence", "staging", "before-target-publish", "after-target-publish", "activation", "after-activation", "confirmed-write", "recovery", "after-restore")
LINUX_POINTS = ("staging", "after-target-publish", "activation", "confirmed-write", "recovery", "after-restore")


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem.replace('-', '_'), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def linux(controller, label, points=None):
    matrix = load(controller / "linux-matrix.py")
    matrix.POINTS = tuple(points or LINUX_POINTS)
    matrix.SCRIPT = matrix.SCRIPT.replace('pb08c-qualification.py', 'pb10-qualification.py')
    if not (controller / f"{label}.pid").exists():
        matrix.start(label, controller / f"{label}-data.raw" if label != "ext4" else None)
    matrix.wait_boot(label)
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w') as archive:
        for name in ('server/app','scripts/pb08c-qualification.py','scripts/pb10-qualification.py','laterna.sh'):
            archive.add(ROOT / name, arcname=name, filter=lambda item: None if '__pycache__' in Path(item.name).parts else item)
    subprocess.run(['ssh','-p',str(matrix.SSH_PORTS[label]),*matrix.ssh_args(label),'qualification@127.0.0.1','tar xf - -C ~/source'], input=payload.getvalue(), check=True)
    failures = matrix.run_matrix(label)
    if failures:
        raise RuntimeError(str(failures))


def windows(controller, label, candidate, points=None):
    # The established controller selects a separate fixed-NTFS guest per label.
    os.environ['LATERNA_WINDOWS_GUEST'] = label
    matrix = load(controller / 'windows-matrix.py')
    if not (controller / f'windows-{label}.pid').exists():
        matrix.qmp.start()
    matrix.wait_boot()
    inputs = ((candidate, r'P:\PB08C\candidate.zip'),
              (ROOT / 'scripts/pb10-qualification.py', r'P:\PB08C\qualification.py'),
              (ROOT / 'scripts/pb08c-qualification.py', r'P:\PB08C\pb08c-qualification.py'))
    for source, destination in inputs:
        subprocess.run(['scp','-O','-P',str(matrix.qmp.ssh_port),'-i',str(controller / 'id_ed25519'),'-o','BatchMode=yes','-o',f'UserKnownHostsFile={controller / ("windows_known_hosts-" + label)}',str(source),'administrator@127.0.0.1:' + destination.replace('\\','/')], check=True, timeout=240)
        expected = hashlib.sha256(source.read_bytes()).hexdigest()
        result = matrix.guest('powershell.exe -NoProfile -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath \'' + destination + '\').Hash"')
        assert result.stdout.strip().lower() == expected
    # Keep the already-qualified embedded Python/SQLite intact; update only the
    # application under test. No mapped executables are overwritten at setup.
    extract = r'''P:\PB08C\runtime\python\python.exe -c "import zipfile; z=zipfile.ZipFile(r'P:\PB08C\candidate.zip'); z.extractall(r'P:\PB08C\runtime',members=[n for n in z.namelist() if n.startswith('server/app/')]); print('RUNTIME_APP_UPDATED')"'''
    result = matrix.guest(extract, timeout=60)
    assert 'RUNTIME_APP_UPDATED' in result.stdout
    cases = [(kind,point) for kind in ('reboot','hard-power-off') for point in (points or WINDOWS_POINTS)]
    if not points or 'confirmed-write' in points:
        cases += [('hard-power-off','confirmed-write')] * 2
    failures = []
    for index,(kind,point) in enumerate(cases):
        process = None
        try:
            before = matrix.boot_id()
            process, fixture = matrix.checkpoint(matrix.case_command(label.title(), point), point)
            after = matrix.restart(kind, before)
            result = matrix.guest(matrix.case_command(label.title(), point, fixture), check=False, timeout=180, harness=True)
            if result.returncode or f'PASS: post-restart invariants for {point}' not in result.stdout:
                raise RuntimeError((result.stderr + result.stdout)[-2500:])
            print(f'NTFS\t{label}\t{kind}\t{point}\t{index}\t{before}\t{after}\tPASS',flush=True)
            matrix.guest(f'rmdir /s /q {fixture}',check=False)
        except Exception as exc:
            failures.append((kind,point))
            print(f'FAIL NTFS {label} {kind} {point}: {exc}',flush=True)
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=15)
    matrix.guest('shutdown.exe /s /t 0',check=False)
    if failures:
        raise RuntimeError(str(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--controller-root',type=Path,required=True)
    parser.add_argument('--platform',choices=('linux','windows'),required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--candidate',type=Path)
    parser.add_argument('--points',nargs='+',choices=WINDOWS_POINTS)
    args = parser.parse_args()
    paths = subprocess.check_output(['git','ls-files','server/app'],cwd=ROOT,text=True).splitlines()
    source = {name:hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in paths}
    committed = {name:hashlib.sha256(subprocess.check_output(['git','show','HEAD:'+name],cwd=ROOT)).hexdigest() for name in paths}
    if source != committed:
        raise RuntimeError('Application tree differs from the committed qualification source')
    head = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    print('SOURCE_HEAD',head,'APP_TREE_SHA256',hashlib.sha256(json.dumps(source,sort_keys=True).encode()).hexdigest(),flush=True)
    if args.platform == 'windows':
        if args.label not in ('profile','portable') or args.candidate is None:
            parser.error('Windows requires Profile/Portable and a synthetic candidate ZIP')
        windows(args.controller_root.resolve(),args.label,args.candidate.resolve(),args.points)
    else:
        if args.label not in ('ext4','btrfs','xfs'):
            parser.error('Unknown Linux filesystem')
        linux(args.controller_root.resolve(),args.label,args.points)


if __name__ == '__main__':
    main()
