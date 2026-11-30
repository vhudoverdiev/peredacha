import re
import unittest
from app import db
from app.models import Task,WorkPoint
from app.routes import _build_apartment_overview
from app.services.task_service import build_task_query
from tests import test_worker_task_updates as fixture


class ApartmentReadinessConsistencyTests(unittest.TestCase):
    setUp=fixture.WorkerTaskUpdatesTests.setUp
    tearDown=fixture.WorkerTaskUpdatesTests.tearDown
    login=fixture.WorkerTaskUpdatesTests.login

    def prepare(self):
        self.manager.role='admin';self.apartment.apartment_number='13';self.point.point_number='11'
        self.task.status='done';self.task.is_done=True
        self.pending=Task(project=self.project,apartment=self.apartment,work_point=self.point,source_uid='pending-13',description='Невыполненное замечание 13',status='not_started',is_done=False)
        db.session.add(self.pending);db.session.commit();self.login(self.manager)

    def test_active_pending_task_is_found_and_counted(self):
        self.prepare()
        result=build_task_query({'q':'13','status':'not_done'},project_id=self.project.id).all()
        self.assertEqual([task.id for task in result],[self.pending.id])
        row=_build_apartment_overview(self.apartment,include_activity=False)
        self.assertEqual((row['total'],row['done'],row['left'],row['percent']),(2,1,1,50))
        for path in ['/apartments?q=13',f'/apartments/{self.apartment.id}']:
            html=self.client.get(path).text
            self.assertRegex(html,r'50(?:\.0)?%')

    def test_inactive_rows_are_explicitly_excluded_from_browser_counts(self):
        self.prepare()
        self.pending.is_missing_in_latest_sync=True
        db.session.add(Task(project=self.project,apartment=self.apartment,work_point=self.point,source_uid='archived-13',description='Архивное замечание 13',status='not_started',is_done=False,is_archived=True))
        db.session.commit()
        html=self.client.get(f'/apartments/{self.apartment.id}').text
        tags=re.findall(r'<div class="apartment-task-item[^>]+>',html)
        self.assertEqual(sum('data-counts-in-readiness="1"' in tag for tag in tags),1)
        self.assertEqual(sum('data-counts-in-readiness="0"' in tag for tag in tags),2)
        self.assertIn('нет в последней синхронизации',html)
        self.assertIn('архив',html)
        self.assertEqual(build_task_query({'q':'13','status':'not_done'},project_id=self.project.id).count(),0)
        self.assertEqual(build_task_query({'q':'13','status':'missing'},project_id=self.project.id).count(),1)

    def test_returning_missing_remark_to_work_restores_search_and_readiness(self):
        from app.services.task_service import change_task_status
        from app.services.excel_import import mark_missing_tasks
        from app.models import ChangeLog
        from app.services.reopened_remarks import REOPENED_ACTION
        self.prepare()
        self.pending.status='done';self.pending.is_done=True;self.pending.is_missing_in_latest_sync=True
        db.session.commit()
        response=self.client.post(f'/tasks/{self.pending.id}/status/not_started',headers={'Accept':'application/json'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json['apartment_stats']['percent'],50)
        self.assertFalse(self.pending.is_missing_in_latest_sync)
        self.assertEqual(build_task_query({'q':'13','status':'not_done'},project_id=self.project.id).one().id,self.pending.id)
        self.assertEqual(ChangeLog.query.filter_by(task_id=self.pending.id,action=REOPENED_ACTION).count(),1)
        mark_missing_tasks(self.project.id,{self.task.source_uid});db.session.commit()
        self.assertFalse(self.pending.is_missing_in_latest_sync)
        self.assertEqual(_build_apartment_overview(self.apartment)['percent'],50)

    def test_repair_uses_ordered_manual_history_and_never_unarchives(self):
        from app.models import ChangeLog
        from app.services.changelog_service import log_change
        from app.services.reopened_remarks import repair_manually_reopened_missing_tasks,REOPENED_ACTION
        self.prepare()
        self.pending.is_missing_in_latest_sync=True
        log_change(self.pending,'missing_in_latest_sync','is_missing_in_latest_sync',False,True)
        db.session.flush()
        log_change(self.pending,'status_change','status','done','not_started',user_id=self.manager.id)
        db.session.commit()
        self.assertEqual(repair_manually_reopened_missing_tasks(),1)
        self.assertEqual(repair_manually_reopened_missing_tasks(),0)
        self.assertFalse(self.pending.is_missing_in_latest_sync)
        self.assertEqual(ChangeLog.query.filter_by(task_id=self.pending.id,action=REOPENED_ACTION).count(),1)
        # A later import must not hide an explicitly reopened remark again.
        self.pending.is_missing_in_latest_sync=True
        log_change(self.pending,'missing_in_latest_sync','is_missing_in_latest_sync',False,True)
        db.session.commit()
        self.assertEqual(repair_manually_reopened_missing_tasks(),1)
        log_change(self.pending,'status_change','status','done','not_started',user_id=self.manager.id)
        self.pending.is_archived=True;db.session.commit()
        self.assertEqual(repair_manually_reopened_missing_tasks(),0)

    def test_repeating_open_status_restores_missing_but_system_status_does_not(self):
        from app.services.task_service import change_task_status
        self.prepare()
        self.pending.is_missing_in_latest_sync=True;db.session.commit()
        change_task_status(self.pending,'not_started')
        self.assertTrue(self.pending.is_missing_in_latest_sync)
        change_task_status(self.pending,'not_started',user_id=self.manager.id)
        self.assertFalse(self.pending.is_missing_in_latest_sync)

    def test_import_preserves_explicit_reopen_even_before_missing_flag(self):
        from app.services.task_service import change_task_status
        from app.services.excel_import import mark_missing_tasks
        self.prepare()
        self.pending.status='done';self.pending.is_done=True;db.session.commit()
        change_task_status(self.pending,'not_started',user_id=self.manager.id)
        mark_missing_tasks(self.project.id,{self.task.source_uid});db.session.commit()
        self.assertFalse(self.pending.is_missing_in_latest_sync)
