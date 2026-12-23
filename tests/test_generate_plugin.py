"""flamapy generate_plugin writes a plugin that flamapy can import."""
import os
import subprocess
import sys

CHECK = """
from importlib import import_module
from flamapy.core.models import VariabilityModel
from flamapy.core.operations import Operation
base = 'flamapy.metamodels.ovm.'
model = import_module(base + 'models.models').OvmModel()
assert isinstance(model, VariabilityModel) and model.get_extension() == 'ovmx'
for module, name in (('valid', 'OvmValid'), ('configurations', 'OvmConfigurations')):
    operation = getattr(import_module(base + 'operations.' + module), name)()
    assert isinstance(operation, Operation) and operation.execute(model) is operation
transformations = {name: import_module(base + 'transformations.' + name)
                   for name in ('text2model', 'model2text', 'model2model')}
transformations['text2model'].OvmTextToModel('x').transform()
transformations['model2text'].OvmModelToText('x', model).transform()
transformations['model2model'].TODOToOvm(model).transform()
"""


def _generate(path):
    return subprocess.run(['flamapy', 'generate_plugin', 'ovm', 'ovmx', str(path)],
                          capture_output=True, text=True, cwd=path.parent)


def test_the_generated_plugin_can_be_imported(tmp_path):
    plugin = tmp_path / 'ovm_metamodel'
    plugin.mkdir()
    done = _generate(plugin)
    assert done.returncode == 0, done.stderr
    files = [path for path in plugin.rglob('*') if path.is_file()]
    assert files and not [path for path in files
                          if '__NAME' in str(path) + path.read_text() or path.suffix == '.tmpl']
    subprocess.run([sys.executable, '-c', CHECK], check=True,
                   env={**os.environ, 'PYTHONPATH': str(plugin)})


def test_a_folder_that_cannot_be_used_is_an_error(tmp_path):
    assert _generate(tmp_path / 'missing').returncode == 1
    (tmp_path / 'used').mkdir()
    (tmp_path / 'used' / 'file').write_text('')
    done = _generate(tmp_path / 'used')
    assert done.returncode == 1 and 'is not empty' in done.stderr
