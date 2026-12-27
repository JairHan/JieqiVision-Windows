"""Incremental build regressions; never modify the real engines or vendor cache."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from build_cache import build_target
import build_engines as engines


class BuildCacheTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / '.build-cache'
        self.source = self.root / 'source'
        self.source.write_bytes(b'v1')
        self.exe = self.root / 'engine.exe'
        self.net = self.root / 'network.nnue'
        self.action = Mock(side_effect=self.produce)

    def produce(self):
        self.exe.write_bytes(b'EXE')
        self.net.write_bytes(b'NET')

    def build(self, *, force=False):
        build_target(self.cache, 'engine', [self.source], [self.exe, self.net],
                     ['unpack'], self.action, force=force)

    def test_hit_and_input_change(self):
        self.build()
        self.source.touch()
        self.build()
        self.action.assert_called_once()
        self.source.write_bytes(b'v2')
        self.build()
        self.assertEqual(self.action.call_count, 2)

    def test_corrupt_missing_or_untrusted_outputs(self):
        self.produce()  # Existing files from before fingerprinting are not trusted.
        self.build()
        self.net.write_bytes(b'BAD')
        self.build()
        self.assertEqual(self.net.read_bytes(), b'NET')
        self.exe.unlink()
        self.build()
        (self.cache / 'engine.sha256').write_bytes(b'broken')
        self.build()
        self.assertEqual(self.action.call_count, 4)

    def test_failed_forced_build_retries_even_with_old_outputs(self):
        self.build()
        self.action.side_effect = RuntimeError('compiler failed')
        with self.assertRaisesRegex(RuntimeError, 'compiler failed'):
            self.build(force=True)
        self.action.side_effect = self.produce
        self.build()
        self.build()
        self.assertEqual(self.action.call_count, 3)

    def test_incomplete_build_not_cached(self):
        self.action.side_effect = lambda: self.exe.write_bytes(b'EXE')
        with self.assertRaisesRegex(RuntimeError, 'network.nnue'):
            self.build()
        self.action.side_effect = self.produce
        self.build()
        self.assertEqual(self.action.call_count, 2)

    def test_external_weight_replaced_only_when_needed(self):
        engines.deploy_weight(self.source, self.net, False)
        with patch.object(engines.shutil, 'copyfile', wraps=engines.shutil.copyfile) as copy:
            engines.deploy_weight(self.source, self.net, False)
            copy.assert_not_called()
            self.net.write_bytes(b'XX')
            engines.deploy_weight(self.source, self.net, False)
            self.assertEqual(self.net.read_bytes(), b'v1')
            self.source.write_bytes(b'v2')
            engines.deploy_weight(self.source, self.net, False)
            self.assertEqual(self.net.read_bytes(), b'v2')
            engines.deploy_weight(self.source, self.net, True)
            self.assertEqual(copy.call_count, 3)

    def test_msvc_reader_and_engine_are_independent(self):
        self.enterContext(patch.multiple(engines, root=self.root, vendor=self.root, cache=self.cache))
        self.enterContext(patch.object(engines.shutil, 'which', return_value=str(self.source)))
        for name in ('windows/reader.cpp', 'JJReader.hpp', 'JJWeights.hpp',
                     'res/source/src/main.cpp', 'res/source/src/nnue/evaluate_nnue.cpp',
                     'res/source/src/nnue/features/half_ka_v2_hm.cpp', 'res/source/src/compression/zip.cpp'):
            source = self.root / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(b'source')
        built = []

        def compile_target(cmd, **kwargs):
            filename = next(arg[4:] for arg in cmd[1:] if arg.startswith('/Fe:'))
            (self.root / filename).write_bytes(b'compiled')
            built.append(filename)

        self.enterContext(patch.object(engines.subprocess, 'run', side_effect=compile_target))
        engines.build_msvc(False)
        built.clear()
        (self.root / 'JJWeights.hpp').write_bytes(b'new templates')
        engines.build_msvc(False)
        self.assertEqual(built, ['reader.dll'])
        built.clear()
        engines.build_msvc(True)
        self.assertEqual(built, ['PikaJieQi.exe'])

    def test_llvm_headers_toolchain_and_flags_are_per_engine(self):
        self.enterContext(patch.multiple(engines, cache=self.cache, out=self.root, vendor=self.root))
        linked = []

        def compile_or_link(cmd, **kwargs):
            target = cmd[cmd.index('-o') + 1]
            target.write_bytes(b'compiled')
            if target.suffix == '.exe':
                linked.append(target.stem)

        self.enterContext(patch.object(engines.subprocess, 'run', side_effect=compile_or_link))
        for folder in ('eleeye/eleeye', 'eleeye/base', 'jqe'):
            (self.root / folder).mkdir(parents=True)
            (self.root / folder / 'test.cpp').write_bytes(b'source')
        header = self.root / 'eleeye/base/base.h'
        header.write_bytes(b'v1')

        def build_both(version='clang1', flags='-O2'):
            engines.build_llvm('ElephantEye', self.root / 'eleeye/eleeye', 'test', flags, version, False)
            engines.build_llvm('JQE', self.root / 'jqe', '*', '-O2', version, False)

        build_both()
        linked.clear()
        with patch.object(engines, 'jobs', 1):
            build_both()
        self.assertEqual(linked, [])
        header.write_bytes(b'v2')
        build_both()
        build_both(flags='-O3')
        self.assertEqual(linked, ['ElephantEye', 'ElephantEye'])
        linked.clear()
        build_both(version='clang2', flags='-O3')
        self.assertEqual(linked, ['ElephantEye', 'JQE'])


if __name__ == '__main__':
    unittest.main()
