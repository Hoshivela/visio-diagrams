"""Regression tests for optional experimental inputs at the session boundary."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from diagram_session import DiagramTool
import session_kernel as kernel
from test_diagram_session import fixture


class OptionalSessionDependenciesTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tool = DiagramTool(Path(self.temp.name) / 'session')

    @staticmethod
    def missing(name):
        raise ModuleNotFoundError(f"No module named '{name}'", name=name)

    def apply(self, command='move'):
        return self.tool.apply(entity_id='alpha', axis='y', delta=.2, units='in',
                               expected_version=1, command_id=command)

    def test_geometry_session_does_not_load_experimental_modules(self):
        with patch.object(kernel.importlib, 'import_module', side_effect=AssertionError('unexpected optional import')):
            self.assertEqual(self.tool.create(fixture())['status'], 'PASS')
            candidate = self.apply()
            self.assertEqual(candidate['status'], 'PASS')
            self.assertEqual(self.tool.reroute(candidate_id=candidate['candidate_id'], expected_version=1,
                                               command_id='route')['status'], 'PASS')

    def test_missing_semantic_extensions_fail_before_routing_then_geometry_succeeds(self):
        with patch.object(kernel.importlib, 'import_module', side_effect=self.missing):
            result = self.tool.create(fixture(), semantic_source={'entities': [], 'relations': []})
        self.assertEqual(result['error_code'], 'UNSUPPORTED')
        self.assertEqual(result['failure_details']['feature'], 'semantic_source')
        self.assertEqual(result['failure_details']['missingModules'], ['semantic_spec', 'render_plan_adapter'])
        self.assertIsNone(self.tool._accepted)
        self.assertEqual((self.tool.accepted_version, self.tool._route_invocations, self.tool._candidates), (0, 0, {}))
        self.assertEqual(self.tool.create(fixture())['status'], 'PASS')
        self.assertEqual(self.apply()['status'], 'PASS')

    def test_missing_recipe_preserves_snapshot_and_existing_candidate(self):
        self.assertEqual(self.tool.create(fixture())['status'], 'PASS')
        candidate = self.apply('before-recipe')['candidate_id']
        before = copy.deepcopy((self.tool._accepted, self.tool._candidates, self.tool.accepted_version))
        routes_before = self.tool._route_invocations
        with patch.dict(self.tool._constraints, {'recipe': {}}), \
             patch.object(kernel.importlib, 'import_module', side_effect=self.missing):
            result = self.apply('unsupported-recipe')
        self.assertEqual(result['error_code'], 'UNSUPPORTED')
        self.assertEqual(result['failure_details']['feature'], 'recipe')
        self.assertEqual(result['failure_details']['missingModules'], ['spatial_constraints', 'spatial_coordination'])
        self.assertEqual((self.tool._accepted, self.tool._candidates, self.tool.accepted_version), before)
        self.assertEqual(self.tool._route_invocations, routes_before)
        self.assertEqual(self.tool.reroute(candidate_id=candidate, expected_version=1,
                                           command_id='recover')['status'], 'PASS')

    def test_missing_transitive_import_keeps_original_failure(self):
        error = ModuleNotFoundError("No module named 'unrelated_dependency'", name='unrelated_dependency')
        with patch.object(kernel.importlib, 'import_module', side_effect=error):
            result = self.tool.create(fixture(), semantic_source={'entities': []})
        self.assertEqual(result['error_code'], 'INTERNAL_ERROR')
        self.assertIn('unrelated_dependency', result['failure_details']['message'])
        self.assertIsNone(self.tool._accepted)
        self.assertEqual(self.tool._route_invocations, 0)

    def test_reroute_missing_extension_keeps_existing_candidate_and_does_not_call_router(self):
        self.assertEqual(self.tool.create(fixture())['status'], 'PASS')
        candidate = self.apply()['candidate_id']
        for feature in ('semantic_source', 'recipe'):
            with self.subTest(feature=feature):
                before = copy.deepcopy((self.tool._accepted, self.tool._candidates, self.tool.accepted_version))
                routes_before = self.tool._route_invocations
                change = patch.object(self.tool, '_semantic', {'entities': []}) if feature == 'semantic_source' \
                    else patch.dict(self.tool._constraints, {'recipe': {}})
                with change, patch.object(kernel.importlib, 'import_module', side_effect=self.missing):
                    result = self.tool.reroute(candidate_id=candidate, expected_version=1,
                                               command_id='missing-' + feature)
                self.assertEqual(result['error_code'], 'UNSUPPORTED')
                self.assertEqual(result['failure_details']['feature'], feature)
                self.assertEqual((self.tool._accepted, self.tool._candidates, self.tool.accepted_version), before)
                self.assertEqual(self.tool._route_invocations, routes_before)
        self.assertEqual(self.tool.reroute(candidate_id=candidate, expected_version=1,
                                           command_id='recover')['status'], 'PASS')

    def test_available_recipe_validator_is_not_ignored(self):
        validate = Mock(return_value=[{'message': 'invalid recipe'}])
        modules = {'spatial_constraints': SimpleNamespace(validate_recipe=validate),
                   'spatial_coordination': SimpleNamespace(_errors=Mock())}
        recipe = {'constraints': [{'kind': 'invalid'}]}
        with patch.object(kernel.importlib, 'import_module', side_effect=modules.__getitem__):
            result = self.tool.create(fixture(), effective_constraints={'recipe': recipe})
        self.assertEqual(result['error_code'], 'UNSUPPORTED')
        self.assertEqual(result['failure_details']['constraints'], [{'message': 'invalid recipe'}])
        validate.assert_called_once_with(recipe, {'alpha', 'omega'})
        self.assertEqual(self.tool._route_invocations, 0)

    def test_validator_exception_is_not_relabelled_as_missing_dependency(self):
        validate = Mock(side_effect=ValueError('semantic validation failed'))
        modules = {'semantic_spec': SimpleNamespace(validate_semantic_spec=validate),
                   'render_plan_adapter': SimpleNamespace()}
        with patch.object(kernel.importlib, 'import_module', side_effect=modules.__getitem__):
            result = self.tool.create(fixture(), semantic_source={'entities': []})
        self.assertEqual(result['error_code'], 'INTERNAL_ERROR')
        self.assertIn('semantic validation failed', result['failure_details']['message'])
        self.assertIsNone(self.tool._accepted)
        self.assertEqual(self.tool._route_invocations, 0)


if __name__ == '__main__':
    unittest.main()
