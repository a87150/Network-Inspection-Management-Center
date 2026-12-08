from datetime import time, timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from net import models as net_models

InspectionProfile = net_models.InspectionProfile
ComputerAnalysisProfile = net_models.ComputerAnalysisProfile
Schedule = net_models.Schedule
TaskRun = net_models.TaskRun
TaskTargetRun = net_models.TaskTargetRun


class TaskProfileContractTests(SimpleTestCase):
    def _errors(self, instance, **kwargs):
        with self.assertRaises(ValidationError) as caught:
            instance.full_clean(validate_unique=False, validate_constraints=False, **kwargs)
        return set(caught.exception.message_dict)

    def test_profile_json_defaults_are_isolated(self):
        first = InspectionProfile()
        second = InspectionProfile()
        first.selected_items.append('cpu')
        first.target_selector['mode'] = 'all'
        analysis_first = ComputerAnalysisProfile()
        analysis_second = ComputerAnalysisProfile()
        analysis_first.site_ip_prefixes['192.0.2'] = 'Site'
        analysis_first.analysis_items.append('activation')

        self.assertEqual((second.selected_items, second.target_selector), ([], {}))
        self.assertEqual(
            (analysis_second.site_ip_prefixes, analysis_second.analysis_items,
             analysis_second.kms_servers), ({}, [], []))

    def test_profile_json_contracts_reject_wrong_shapes(self):
        cases = (
            (InspectionProfile(name='a', device_type='server', selected_items=['cpu', 'cpu']),
             {'selected_items'}),
            (InspectionProfile(name='a', device_type='server', target_selector=[]),
             {'target_selector'}),
            (InspectionProfile(name='a', device_type='server', selected_items={}),
             {'selected_items'}),
            (InspectionProfile(name='a', device_type='server',
                               timeout_seconds=0, concurrent_workers=0),
             {'timeout_seconds', 'concurrent_workers'}),
            (ComputerAnalysisProfile(name='a', kms_servers={'s': 'kms.test'},
                                     analysis_items=['activation', 1]),
             {'kms_servers', 'analysis_items'}),
            (ComputerAnalysisProfile(name='a', kms_servers={}, analysis_items={}),
             {'kms_servers', 'analysis_items'}),
        )
        for profile, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(self._errors(profile), expected)


class ScheduleContractTests(SimpleTestCase):
    def _errors(self, schedule):
        with self.assertRaises(ValidationError) as caught:
            schedule.full_clean(
                exclude={'inspection_profile', 'analysis_profile'},
                validate_unique=False, validate_constraints=False,
            )
        return set(caught.exception.message_dict)

    def test_schedule_shape_rules(self):
        cases = (
            (Schedule(inspection_profile=InspectionProfile(), kind='cron'), {'kind'}),
            (Schedule(inspection_profile=InspectionProfile(),
                      analysis_profile=ComputerAnalysisProfile(), kind='daily',
                      daily_time=time(2, 30)),
             {'inspection_profile', 'analysis_profile', 'people_source'}),
            (Schedule(inspection_profile=InspectionProfile(), kind='interval',
                      daily_time=time(2, 30)),
             {'interval_value', 'interval_unit', 'daily_time'}),
            (Schedule(analysis_profile=ComputerAnalysisProfile(), kind='daily',
                      interval_value=2, interval_unit='hours'),
             {'interval_value', 'interval_unit', 'daily_time'}),
        )
        for schedule, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(self._errors(schedule), expected)


class TaskRunContractTests(SimpleTestCase):
    def _errors(self, task):
        with self.assertRaises(ValidationError) as caught:
            task.full_clean(
                exclude={'inspection_profile', 'analysis_profile', 'schedule'},
                validate_unique=False, validate_constraints=False,
            )
        return set(caught.exception.message_dict)

    def _valid(self, instance, **kwargs):
        instance.full_clean(validate_unique=False, validate_constraints=False, **kwargs)

    def test_scope_key_ignores_json_order_and_selection_metadata(self):
        def key(**scope):
            return TaskRun.build_scope_key(
                task_type='inspection', profile_id='profile-a',
                target_scope_snapshot=scope,
            )

        selected = key(mode='selected', target_type='server',
                       target_ids=['server-b', 'server-a'])
        self.assertEqual(selected, key(mode='selected', target_type='server',
                                      target_ids=['server-a', 'server-b']))
        self.assertEqual(selected, key(mode='all', target_type='server',
                                      target_ids=['server-a', 'server-b']))
        self.assertEqual(len(selected), 64)
        self.assertNotEqual(selected, key(mode='selected', target_type='monitor',
                                          target_ids=['server-a', 'server-b']))
        self.assertNotEqual(
            selected,
            TaskRun.build_scope_key(
                task_type='inspection', profile_id='profile-b',
                target_scope_snapshot={'mode': 'selected', 'target_type': 'server',
                                       'target_ids': ['server-a', 'server-b']},
            ),
        )

    def test_task_profile_and_schedule_pairing(self):
        cases = (
            (TaskRun(task_type='inspection', analysis_profile=ComputerAnalysisProfile(),
                     scope_key='a' * 64),
             {'inspection_profile', 'analysis_profile'}),
            (TaskRun(task_type='inspection', source='scheduled',
                     inspection_profile=InspectionProfile(), scope_key='a' * 64),
             {'schedule'}),
        )
        for task, expected in cases:
            with self.subTest(expected=expected):
                self.assertTrue(expected <= self._errors(task))

        for profile_field, task_type, profile_cls in (
            ('inspection_profile', 'inspection', InspectionProfile),
            ('analysis_profile', 'computer_analysis', ComputerAnalysisProfile),
        ):
            schedule = (Schedule(inspection_profile=InspectionProfile(name='s1', device_type='server'),
                                 kind='interval', interval_value=1, interval_unit='hours')
                        if profile_field == 'inspection_profile'
                        else Schedule(analysis_profile=ComputerAnalysisProfile(name='s2'),
                                      kind='daily', daily_time=time(2, 30)))
            task = TaskRun(
                task_type=task_type, source='scheduled',
                **{profile_field: profile_cls(name='selected<%s>' % profile_field)},
                schedule=schedule, scope_key='a' * 64,
            )
            with self.subTest(task_type=task_type):
                self.assertEqual(self._errors(task), {'schedule'})

    def test_task_snapshots_enforce_json_contracts(self):
        task = TaskRun(
            task_type='inspection', inspection_profile=InspectionProfile(),
            profile_snapshot=[], parameters_snapshot=[], selected_items_snapshot=['cpu', 1],
            target_scope_snapshot=[], scope_key='a' * 64,
        )
        self.assertEqual(self._errors(task), {
            'profile_snapshot', 'parameters_snapshot',
            'selected_items_snapshot', 'target_scope_snapshot',
        })
        non_json = TaskRun(task_type='inspection', inspection_profile=InspectionProfile(),
                           parameters_snapshot={'invalid': {1, 2}}, scope_key='a' * 64)
        self.assertEqual(self._errors(non_json), {'parameters_snapshot'})

    def test_task_and_target_snapshot_defaults_are_isolated(self):
        first_task, second_task = TaskRun(), TaskRun()
        first_target, second_target = TaskTargetRun(), TaskTargetRun()
        first_task.parameters_snapshot['threads'] = 8
        first_task.selected_items_snapshot.append('cpu')
        first_target.target_snapshot['ip'] = '192.0.2.1'

        self.assertEqual(second_task.parameters_snapshot, {})
        self.assertEqual(second_task.selected_items_snapshot, [])
        self.assertEqual(second_target.target_snapshot, {})

    def test_running_and_terminal_task_shapes(self):
        now = timezone.now()
        running = TaskRun(task_type='inspection', inspection_profile=InspectionProfile(),
                          status='running', scope_key='a' * 64)
        self.assertEqual(self._errors(running),
                         {'started_at', 'worker_id', 'lease_expires_at'})

        finished_while_running = TaskRun(
            task_type='inspection', inspection_profile=InspectionProfile(),
            status='running', started_at=now, finished_at=now, worker_id='worker-a',
            lease_expires_at=now + timedelta(minutes=1), scope_key='a' * 64,
        )
        self.assertEqual(self._errors(finished_while_running), {'finished_at'})

        for status in ('success', 'partial', 'failed', 'cancelled'):
            task = TaskRun(task_type='inspection', inspection_profile=InspectionProfile(),
                           status=status, progress=100, scope_key='a' * 64)
            with self.subTest(status=status):
                self.assertIn('finished_at', self._errors(task))

    def test_completed_outcome_states_require_full_aggregation(self):
        now = timezone.now()

        def task(status, **kwargs):
            return TaskRun(task_type='inspection', inspection_profile=InspectionProfile(),
                           status=status, finished_at=now, scope_key='a' * 64, **kwargs)

        for invalid in (
            task('success', progress=25, total_targets=4, completed_targets=1,
                 successful_targets=1),
            task('partial', progress=100, total_targets=2, completed_targets=2,
                 successful_targets=2, failed_targets=0),
            task('failed', progress=100, total_targets=2, completed_targets=2,
                 successful_targets=1, failed_targets=1),
        ):
            with self.subTest(status=invalid.status):
                self.assertTrue(self._errors(invalid))

        for valid in (
            task('success', progress=100, total_targets=2, completed_targets=2,
                 successful_targets=2, failed_targets=0),
            task('partial', progress=100, total_targets=2, completed_targets=2,
                 successful_targets=1, failed_targets=1),
            task('failed', progress=100, total_targets=2, completed_targets=2,
                 successful_targets=0, failed_targets=2),
            task('cancelled', progress=50, total_targets=2, completed_targets=1,
                 successful_targets=1, failed_targets=0),
        ):
            with self.subTest(status=valid.status):
                self._valid(valid, exclude={'inspection_profile', 'analysis_profile',
                                            'schedule'})

    def test_task_progress_counts_and_timing_are_consistent(self):
        now = timezone.now()
        task = TaskRun(
            task_type='inspection', inspection_profile=InspectionProfile(),
            progress=101, total_targets=1, completed_targets=2, successful_targets=2,
            failed_targets=1, started_at=now, finished_at=now - timedelta(seconds=1),
            scope_key='a' * 64,
        )
        self.assertTrue({
            'progress', 'completed_targets', 'successful_targets',
            'failed_targets', 'finished_at',
        } <= self._errors(task))

    def test_dynamic_records_link_to_target_runs_without_owning_history(self):
        for record_model in (
            net_models.ComputerAnalysis,
            net_models.Network_Device_Inspection,
            net_models.Server_Inspection,
            net_models.Monitor_Inspection,
        ):
            with self.subTest(model=record_model.__name__):
                field = record_model._meta.get_field('task_target')
                self.assertIs(field.remote_field.model, TaskTargetRun)

    def _target_errors(self, target):
        with self.assertRaises(ValidationError) as caught:
            target.full_clean(exclude={'task'}, validate_unique=False,
                              validate_constraints=False)
        return set(caught.exception.message_dict)

    def test_target_snapshots_results_and_timestamps(self):
        target = TaskTargetRun(task=TaskRun(), target_type='server', target_id='server-a',
                               target_snapshot=[], result_snapshot=[])
        self.assertEqual(self._target_errors(target), {'target_snapshot', 'result_snapshot'})

        half_result = TaskTargetRun(task=TaskRun(), target_type='server',
                                    target_id='server-a', result_type='server_inspection')
        self.assertEqual(self._target_errors(half_result), {'result_id'})

        for status, expected in (('running', {'started_at'}), ('success', {'finished_at'})):
            item = TaskTargetRun(task=TaskRun(), target_type='server',
                                 target_id='server-%s' % status, status=status)
            with self.subTest(status=status):
                self.assertEqual(self._target_errors(item), expected)

    def test_target_type_must_match_the_task_profile(self):
        inspection_types = ('network_device', 'server', 'monitor')
        all_target_types = (*inspection_types, 'computer_log')
        tasks = [
            (TaskRun(task_type='inspection',
                     inspection_profile=InspectionProfile(device_type=profile_type)),
             (profile_type,))
            for profile_type in inspection_types
        ] + [(TaskRun(task_type='computer_analysis',
                      analysis_profile=ComputerAnalysisProfile()), ('computer_log',))]
        for task, applicable in tasks:
            for target_type in all_target_types:
                target = TaskTargetRun(task=task, target_type=target_type,
                                       target_id='%s-a' % target_type)
                with self.subTest(target_type=target_type, applicable=applicable):
                    if target_type in applicable:
                        self._valid(target, exclude={'task'})
                    else:
                        self.assertEqual(self._target_errors(target), {'target_type'})


class TaskModelDatabaseTests(TestCase):
    def setUp(self):
        self.profile = InspectionProfile.objects.create(
            name='服务器默认巡检', device_type='server', selected_items=['cpu'],
        )

    def _create_task(self, *, target_ids=None, status='queued', scope_snapshot=None):
        return TaskRun.objects.create(
            task_type='inspection', inspection_profile=self.profile, status=status,
            profile_snapshot={'name': self.profile.name},
            selected_items_snapshot=['cpu'],
            target_scope_snapshot=scope_snapshot or {
                'mode': 'selected', 'target_type': 'server',
                'target_ids': target_ids or ['server-a'],
            },
            scope_key='',
        )

    def test_active_duplicate_scope_is_rejected_by_portable_unique_slot(self):
        first = self._create_task()
        self.assertEqual((len(first.scope_key), first.active_scope_key),
                         (64, first.scope_key))
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._create_task()

        different_scope = self._create_task(target_ids=['server-b'])
        self.assertNotEqual(first.scope_key, different_scope.scope_key)

    def test_same_actual_targets_from_different_modes_conflict_in_database(self):
        self._create_task(scope_snapshot={
            'mode': 'all', 'target_type': 'server',
            'target_ids': ['server-a', 'server-b'],
        })
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._create_task(scope_snapshot={
                'mode': 'filtered', 'filter_query': 'os=linux',
                'target_type': 'server', 'target_ids': ['server-b', 'server-a'],
            })

    def test_database_rejects_a_broken_active_scope_slot(self):
        task = self._create_task()
        for broken in ({'active_scope_key': None}, {'active_scope_key': 'f' * 64}):
            with self.subTest(broken=broken), self.assertRaises(IntegrityError), \
                    transaction.atomic():
                TaskRun.objects.filter(pk=task.pk).update(**broken)

    def test_database_rejects_invalid_terminal_and_running_shapes(self):
        unfinished = self._create_task(target_ids=['server-a', 'server-b'])
        running_finished = self._create_task(target_ids=['server-c'])
        now = timezone.now()

        with self.assertRaises(IntegrityError), transaction.atomic():
            TaskRun.objects.filter(pk=unfinished.pk).update(
                status='success', active_scope_key=None, progress=25,
                completed_targets=1, successful_targets=1,
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            TaskRun.objects.filter(pk=running_finished.pk).update(
                status='running', started_at=now, finished_at=now, worker_id='worker-a',
                lease_expires_at=now + timedelta(minutes=1),
            )

    def test_database_accepts_valid_outcomes_and_cancelled_partial_progress(self):
        now = timezone.now()
        outcomes = {
            'success': dict(progress=100, completed_targets=2, successful_targets=2,
                            failed_targets=0),
            'partial': dict(progress=100, completed_targets=2, successful_targets=1,
                            failed_targets=1),
            'failed': dict(progress=100, completed_targets=2, successful_targets=0,
                           failed_targets=2),
            'cancelled': dict(progress=50, completed_targets=1, successful_targets=1,
                              failed_targets=0),
        }
        for status, counters in outcomes.items():
            task = self._create_task(target_ids=['%s-a' % status, '%s-b' % status])
            TaskRun.objects.filter(pk=task.pk).update(
                status=status, active_scope_key=None, finished_at=now,
                total_targets=2, lease_expires_at=None, **counters,
            )

        self.assertEqual(
            set(TaskRun.objects.filter(active_scope_key__isnull=True)
                .values_list('status', flat=True)),
            set(outcomes),
        )

    def test_database_and_model_accept_parent_partial_with_no_successful_targets(self):
        task = self._create_task(target_ids=['partial-only'])
        TaskRun.objects.filter(pk=task.pk).update(
            status='partial', active_scope_key=None, finished_at=timezone.now(),
            progress=100, total_targets=1, completed_targets=1,
            successful_targets=0, failed_targets=1, lease_expires_at=None,
        )

        task.refresh_from_db()
        task.full_clean()
        self.assertEqual((task.status, task.successful_targets, task.failed_targets),
                         (TaskRun.Status.PARTIAL, 0, 1))

    def test_terminal_task_releases_scope_for_a_later_run(self):
        task = self._create_task()
        task.status = TaskRun.Status.SUCCESS
        task.finished_at = timezone.now()
        task.progress = 100
        task.save(update_fields={'status', 'finished_at', 'progress'})

        self.assertIsNone(task.active_scope_key)
        self.assertEqual(self._create_task().scope_key, task.scope_key)

    def test_duplicate_target_identity_is_rejected(self):
        task = self._create_task()
        TaskTargetRun.objects.create(task=task, target_type='server',
                                     target_id='server-a', status='running')
        with self.assertRaises(IntegrityError), transaction.atomic():
            TaskTargetRun.objects.create(task=task, target_type='server',
                                         target_id='server-a', status='running')

    def test_history_relations_are_protected_from_parent_deletion(self):
        task = self._create_task()
        target = TaskTargetRun.objects.create(task=task, target_type='server',
                                              target_id='server-a')
        server = net_models.Server.objects.create(ip='192.0.2.90')
        net_models.Server_Inspection.objects.create(server=server, task_target=target)

        for victim in (self.profile, task, target):
            with self.subTest(victim=type(victim).__name__), self.assertRaises(ProtectedError):
                victim.delete()

    def test_task_and_target_execution_snapshots_cannot_be_rewritten(self):
        task = self._create_task()
        target = TaskTargetRun.objects.create(task=task, target_type='server',
                                              target_id='server-a',
                                              target_snapshot={'ip': '192.0.2.90'})
        task.parameters_snapshot = {'threads': 32}
        target.target_snapshot = {'ip': '192.0.2.91'}

        with self.assertRaises(ValidationError):
            task.save(update_fields={'parameters_snapshot'})
        with self.assertRaises(ValidationError):
            target.save(update_fields={'target_snapshot'})

        task.refresh_from_db()
        target.refresh_from_db()
        self.assertEqual(task.parameters_snapshot, {})
        self.assertEqual(target.target_snapshot, {'ip': '192.0.2.90'})

    def test_target_result_can_be_populated_and_retried_before_terminal(self):
        target = TaskTargetRun.objects.create(
            task=self._create_task(), target_type='server', target_id='server-a')
        target.status = TaskRun.Status.RUNNING
        target.started_at = timezone.now()
        target.attempt_count = 1
        target.result_type = 'server_inspection'
        target.result_id = 'attempt-1'
        target.result_snapshot = {'cpu': 91}
        target.save()

        target.attempt_count = 2
        target.result_id = 'attempt-2'
        target.result_snapshot = {'cpu': 42}
        target.save()

        target.refresh_from_db()
        self.assertEqual((target.attempt_count, target.result_id, target.result_snapshot),
                         (2, 'attempt-2', {'cpu': 42}))

    def test_target_result_can_be_finalized_during_terminal_transition(self):
        target = TaskTargetRun.objects.create(
            task=self._create_task(), target_type='server', target_id='server-a',
            status=TaskRun.Status.RUNNING, started_at=timezone.now(),
            result_type='server_inspection', result_id='attempt-1',
        )
        target.status = TaskRun.Status.SUCCESS
        target.finished_at = timezone.now()
        target.result_id = 'final-result'
        target.result_snapshot = {'cpu': 20}
        target.save()

        target.refresh_from_db()
        self.assertEqual((target.status, target.result_id, target.result_snapshot),
                         (TaskRun.Status.SUCCESS, 'final-result', {'cpu': 20}))

    def test_terminal_target_result_reference_and_snapshot_cannot_be_changed(self):
        target = TaskTargetRun.objects.create(
            task=self._create_task(), target_type='server', target_id='server-a',
            status=TaskRun.Status.SUCCESS, started_at=timezone.now(),
            finished_at=timezone.now(), result_type='server_inspection',
            result_id='final-result', result_snapshot={'cpu': 20},
        )
        target.result_type = 'replacement'
        target.result_id = 'replacement-result'
        target.result_snapshot = {'cpu': 99}

        with self.assertRaises(ValidationError) as caught:
            target.save()

        self.assertEqual(set(caught.exception.message_dict),
                         {'result_type', 'result_id', 'result_snapshot'})
        target.refresh_from_db()
        self.assertEqual((target.result_type, target.result_id, target.result_snapshot),
                         ('server_inspection', 'final-result', {'cpu': 20}))

    def test_terminal_target_cannot_be_reopened_and_keeps_its_result(self):
        task = self._create_task()
        for terminal_status in (TaskRun.Status.SUCCESS, TaskRun.Status.PARTIAL,
                                TaskRun.Status.FAILED, TaskRun.Status.CANCELLED):
            for active_status in (TaskRun.Status.QUEUED, TaskRun.Status.RUNNING):
                target = TaskTargetRun.objects.create(
                    task=task, target_type='server',
                    target_id='%s-%s' % (terminal_status, active_status),
                    status=terminal_status, started_at=timezone.now(),
                    finished_at=timezone.now(), result_type='server_inspection',
                    result_id='final-result', result_snapshot={'cpu': 20},
                )
                target.status = active_status
                target.finished_at = None
                with self.subTest(terminal=terminal_status, active=active_status):
                    with self.assertRaises(ValidationError) as caught:
                        target.save()
                    self.assertEqual(set(caught.exception.message_dict), {'status'})
                    target.refresh_from_db()
                    self.assertEqual(
                        (target.status, target.result_id, target.result_snapshot),
                        (terminal_status, 'final-result', {'cpu': 20}))

    def test_database_rejects_unsupported_or_ambiguous_schedule_shapes(self):
        analysis_profile = ComputerAnalysisProfile.objects.create(name='终端日志分析')
        for invalid in (
            {'inspection_profile': self.profile, 'kind': 'cron'},
            {'inspection_profile': self.profile, 'analysis_profile': analysis_profile,
             'kind': 'daily', 'daily_time': time(2, 30)},
            {'inspection_profile': self.profile, 'kind': 'interval'},
            {'inspection_profile': self.profile, 'kind': 'interval',
             'interval_value': 0, 'interval_unit': 'minutes'},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(IntegrityError), \
                    transaction.atomic():
                Schedule.objects.create(**invalid)
