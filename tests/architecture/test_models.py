from django.test import TestCase

from net import models as net_models

Computer = net_models.Computer
ComputerAnalysis = getattr(net_models, 'ComputerAnalysis', None)
Error_Monitor = getattr(net_models, 'Error_Monitor', None)
Error_Network_Device = getattr(net_models, 'Error_Network_Device', None)
Error_Server = getattr(net_models, 'Error_Server', None)
Monitor_Inspection = net_models.Monitor_Inspection
Network_Device_Inspection = net_models.Network_Device_Inspection
Server_Inspection = net_models.Server_Inspection


class StaticAndDynamicModelBoundaryTests(TestCase):
    def test_computer_static_model_has_no_live_resource_fields(self):
        names = {field.name for field in Computer._meta.fields}
        self.assertFalse({'cpu_usage', 'memory_usage', 'cpu_temperature'} & names)

    def test_dynamic_records_share_target_timing_and_result_fields(self):
        for model, target_name in (
            (ComputerAnalysis, 'computer'),
            (Network_Device_Inspection, 'device'),
            (Server_Inspection, 'server'),
            (Monitor_Inspection, 'monitor'),
        ):
            with self.subTest(model=model.__name__):
                self.assertIsNotNone(model, 'dynamic record model is not publicly exported')
                names = {field.name for field in model._meta.fields}
                self.assertIsNotNone(model._meta.get_field(target_name))
                self.assertIsNotNone(model._meta.get_field('created_at'))
                self.assertTrue(
                    {target_name, 'status', 'started_at', 'finished_at', 'summary', 'details'}
                    <= names,
                )

    def test_pc_analysis_owns_its_findings_without_a_duplicate_error_model(self):
        self.assertFalse(hasattr(net_models, 'Error_Computer'))
        names = {field.name for field in ComputerAnalysis._meta.fields}
        self.assertTrue({'exceptions', 'actionable_issue_count'} <= names)

    def test_infrastructure_error_models_link_to_their_dynamic_record(self):
        for error_model, record_model in (
            (Error_Network_Device, Network_Device_Inspection),
            (Error_Server, Server_Inspection),
            (Error_Monitor, Monitor_Inspection),
        ):
            self.assertIsNotNone(error_model, 'error model is not publicly exported')
            self.assertIs(
                error_model._meta.get_field('inspection').remote_field.model, record_model)
