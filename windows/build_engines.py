"""Build Windows engines and the capture DLL, reusing verified local outputs."""
import argparse
import concurrent.futures
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from build_cache import build_target, file_hashes, sha256

root = Path(__file__).resolve().parents[1]
vendor = root / 'vendor'
cache = vendor / '.build-cache'
out = vendor / 'engines'
compiler = vendor / 'llvm-mingw-20250613-ucrt-x86_64/bin/clang++.exe'
jobs = max(1, min(64, int(os.environ.get('JIEQI_BUILD_JOBS', os.cpu_count() or 1))))

# The ordered list of translation units is also the link order.
ENGINES = [
    ('JQE', 'jqe/engine/src', '*', '-std=c++20'),
    ('ElephantEye', 'eleeye/eleeye',
     '../base/pipe ucci pregen position genmoves hash book movesort preeval evaluate search eleeye',
     '-std=c++14'),
    ('PikafishNext', 'pika-next/src', '*',
     '-std=c++17 -DIS_64BIT -DUSE_POPCNT -DUSE_SSE2 -DUSE_SSSE3 -DUSE_SSE41 -msse4.1 -DZSTD_DISABLE_ASM'),
    ('FairyStockfish', 'fairy/src',
     'benchmark bitbase bitboard endgame evaluate main material misc movegen movepick pawns position '
     'psqt search thread timeman tt uci ucioption tune syzygy/tbprobe nnue/evaluate_nnue '
     'nnue/features/half_ka_v2 partner parser piece variant xboard nnue/features/half_ka_v2_variants',
     '-std=c++17 -DIS_64BIT -DUSE_POPCNT -DLARGEBOARDS -DPRECOMPUTED_MAGICS '
     '-DUSE_SSE2 -DNNUE_EMBEDDING_OFF'),
]


def headers(folder):
    return sorted(p for p in folder.rglob('*') if p.suffix.lower() in
                  {'.h', '.hh', '.hpp', '.hxx', '.inc', '.inl', '.ipp', '.tpp'})


def build_msvc(force):
    # Run after vcvars64.bat, so this identifies the actual selected toolset and SDK.
    tools = []
    for name in ('cl.exe', 'link.exe'):
        path = shutil.which(name)
        if not path:
            sys.exit(f'{name} not found. Run windows/build.cmd to initialize MSVC.')
        tools.append(Path(path))
    env = {k: os.environ.get(k) for k in ('VCToolsVersion', 'WindowsSDKVersion', 'INCLUDE',
                                         'LIB', 'CL', '_CL_', 'LINK', '_LINK_')}
    toolchain = [file_hashes(tools), env]
    common = ['/nologo', '/std:c++17', '/O2', '/EHsc', '/utf-8']

    def compile_target(filename, sources, includes, flags, link, *, rebuild=False):
        args = [*common, *flags, '/Fe:' + filename, *map(str, sources), *link]
        # Parallelism affects scheduling only, not the target fingerprint.
        parallel = [f'/MP{jobs}'] if len(sources) > 1 else []
        build_target(cache, filename, sources + includes, [vendor / filename], [toolchain, args],
                     lambda: subprocess.run([tools[0], *parallel, *args], cwd=vendor, check=True),
                     force=rebuild)

    src = root / 'res/source/src'
    sources = sorted(src.glob('*.cpp')) + [src / 'nnue/evaluate_nnue.cpp',
                                          src / 'nnue/features/half_ka_v2_hm.cpp',
                                          src / 'compression/zip.cpp']
    # Match the 8 MiB search thread stack in thread_win32_osx.h for deep searches.
    compile_target('PikaJieQi.exe', sources, headers(src), ['/DNDEBUG', '/DUSE_POPCNT'],
                   ['advapi32.lib', '/link', '/STACK:8388608'], rebuild=force)
    compile_target('reader.dll', [root / 'windows/reader.cpp'],
                   [root / 'JJReader.hpp', root / 'JJWeights.hpp'], ['/LD'], [])


def build_llvm(name, folder, files, options, toolchain, force):
    if files == '*':
        sources = sorted(p for p in folder.rglob('*.cpp') if 'universal' not in p.parts)
    else:
        sources = [folder / (stem + '.cpp') for stem in files.split()]
    # ElephantEye also includes headers from its sibling base/ directory.
    includes = headers(folder.parent if name == 'ElephantEye' else folder)
    dest = (out / 'Latest' if name == 'PikafishNext' else out) / (name + '.exe')
    flags = ['-O3', '-DNDEBUG', '-I.', '-mpopcnt', *options.split()]
    link = ['-static', '-s', '-ladvapi32', '-lpsapi', '-lbcrypt', '-lwinpthread']

    def compile_engine():
        with (vendor / (name + '.log')).open('w') as log:
            def run(args):
                subprocess.run([compiler, *args], cwd=folder, stdout=log,
                               stderr=subprocess.STDOUT, check=True)

            def compile_file(file):
                obj = vendor / (name + '-' + file.stem + '.o')
                run([*flags, '-c', file, '-o', obj])
                return obj

            with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
                objects = list(pool.map(compile_file, sources))
            run([*objects, '-o', dest, *link])

    build_target(cache, name, sources + includes, [dest], [toolchain, flags, link],
                 compile_engine, force=force)


def deploy_releases(force):
    ab = vendor / 'ab.zip'
    ab_files = [('AB-JChess-20261215/abjchess-20261215.nnue', out / 'abjchess-20261215.nnue'),
                ('AB-JChess-20261215/abjchess-windows-x86-64.exe', out / 'ABJChess.exe')]

    def unpack_ab():
        with zipfile.ZipFile(ab) as archive:
            for member, dest in ab_files:
                dest.write_bytes(archive.read(member))

    build_target(cache, 'ABJChess', [ab], [dest for _, dest in ab_files],
                 [member for member, _ in ab_files], unpack_ab, force=force)

    pika = vendor / 'Pikafish.2026-09-06.7z'
    binary = 'Pikafish-Windows-x86-64-universal.exe'
    network = 'pikafish.nnue'
    expected = '7d13d73569a9b571ba0eb20cf1596247bc2a42738967e61afef6482b231e900e'

    def unpack_pika():
        with tempfile.TemporaryDirectory(dir=vendor) as tmp:
            subprocess.run(['tar.exe', '-xf', pika, '-C', tmp, network, binary], check=True)
            if sha256(Path(tmp) / network) != expected:
                raise ValueError('Pikafish NNUE mismatch')
            (Path(tmp) / network).replace(out / network)
            (Path(tmp) / binary).replace(out / 'Pikafish.exe')

    build_target(cache, 'Pikafish', [pika], [out / network, out / 'Pikafish.exe'],
                 [network, binary, expected], unpack_pika, force=force)

    # External weights are not compiled into the engines. Compare the two files
    # directly so a new weight never triggers a compiler or needs a stamp.
    for source, dest in [('it014.jqn', 'it014.jqn'),
                         ('xiangqi-c07e94a5c7cb.nnue', 'xiangqi-c07e94a5c7cb.nnue'),
                         ('master.nnue', 'Latest/pikafish.nnue')]:
        deploy_weight(vendor / source, out / dest, force)


def deploy_weight(source, target, force):
    digest = sha256(source)
    if not force and target.is_file() and sha256(target) == digest:
        print(f'[cached] {target.name}', flush=True)
        return
    print(f'[copy] {target.name}', flush=True)
    shutil.copyfile(source, target)
    if sha256(target) != digest:
        raise ValueError(f'Weight verification failed: {target}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--msvc', action='store_true', help='Build PikaJieQi and reader from build.cmd')
    parser.add_argument('--force', action='store_true', help='Ignore engine caches')
    parser.add_argument('engines', nargs='*', help='Optional LLVM engine names')
    args = parser.parse_args()
    if args.msvc:
        build_msvc(args.force)
        return

    (out / 'Latest').mkdir(parents=True, exist_ok=True)
    deploy_releases(args.force)
    # clang++.exe is a small wrapper; ask the underlying compiler for its version.
    toolchain = [subprocess.check_output([compiler, '--version'], encoding='utf8'),
                 file_hashes([compiler, compiler.with_name('ld.lld.exe'),
                              compiler.with_name('x86_64-w64-windows-gnu.cfg')]),
                 {k: os.environ.get(k) for k in ('CPATH', 'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH')}]
    failed = []
    for name, folder, files, options in ENGINES:
        if args.engines and name not in args.engines:
            continue
        try:
            build_llvm(name, root / 'res/engines' / folder, files, options, toolchain, args.force)
        except subprocess.CalledProcessError:
            failed.append(name)
    if failed:
        sys.exit('Check vendor/*.log for ' + str(failed))


if __name__ == '__main__':
    main()
