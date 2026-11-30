import unittest
from urllib.parse import urlparse, parse_qs
from app import db
from app.models import Project, Apartment
from tests import test_worker_task_updates as fixture


class TabProjectContextTests(unittest.TestCase):
    setUp = fixture.WorkerTaskUpdatesTests.setUp
    tearDown = fixture.WorkerTaskUpdatesTests.tearDown
    login = fixture.WorkerTaskUpdatesTests.login

    def prepare(self):
        self.manager.role='admin'
        self.second=Project(name='Second tab project')
        db.session.add(self.second);db.session.flush()
        db.session.add(Apartment(project=self.second,apartment_number='999'))
        db.session.commit();self.login(self.manager)

    def test_two_tabs_refresh_and_filters_keep_their_project(self):
        self.prepare()
        first=self.client.get(f'/objects/{self.project.id}/open')
        first_url=first.location
        self.assertEqual(parse_qs(urlparse(first_url).query)['_project'],[str(self.project.id)])
        second=self.client.get(f'/objects/{self.second.id}/open')
        self.assertEqual(parse_qs(urlparse(second.location).query)['_project'],[str(self.second.id)])
        for _ in range(2):
            html=self.client.get(first_url).text
            self.assertIn(f'data-navigation-project="{self.project.id}"',html)
            self.assertIn(f'/apartments?_project={self.project.id}',html)
            html=self.client.get(second.location).text
            self.assertIn(f'data-navigation-project="{self.second.id}"',html)
        first_rooms=self.client.get(f'/apartments?_project={self.project.id}&q=173').text
        self.assertIn('кв 173',first_rooms)
        self.assertNotIn('Second tab project</span>',first_rooms)

    def test_header_and_form_context_do_not_modify_shared_selection(self):
        self.prepare()
        with self.client.session_transaction() as session:session['current_project_id']=self.second.id
        html=self.client.get('/apartments',headers={'X-CRM-Project':str(self.project.id)}).text
        self.assertIn(f'data-navigation-project="{self.project.id}"',html)
        with self.client.session_transaction() as session:self.assertEqual(session['current_project_id'],self.second.id)

    def test_explicit_context_cannot_bypass_access_or_fall_back(self):
        self.prepare()
        self.manager.role='manager';db.session.commit();self.login(self.manager)
        self.assertEqual(self.client.get(f'/apartments?_project={self.second.id}').status_code,404)
        self.assertEqual(self.client.get('/apartments?_project=999999').status_code,404)
        self.assertEqual(self.client.get('/apartments?_project=bad').status_code,400)

    def test_scoped_post_changes_only_the_tab_project(self):
        self.prepare()
        with self.client.session_transaction() as session:session['current_project_id']=self.second.id
        response=self.client.post(f'/apartments/{self.apartment.id}/po-status?_project={self.project.id}',data={'po_status':'thrown'},headers={'Accept':'application/json'})
        self.assertEqual(response.status_code,200)
        db.session.refresh(self.apartment)
        self.assertEqual(self.apartment.po_status,'thrown')
        response=self.client.post(f'/apartments/{self.apartment.id}/po-status?_project={self.second.id}',data={'po_status':'not_ready'},headers={'Accept':'application/json'})
        self.assertEqual(response.status_code,404)
        db.session.refresh(self.apartment)
        self.assertEqual(self.apartment.po_status,'thrown')

    def test_project_parameter_does_not_disable_fast_pagination(self):
        from unittest.mock import patch
        from app.routes import _build_apartment_overview
        self.prepare()
        db.session.add_all([Apartment(project=self.project,apartment_number=str(i+1000)) for i in range(60)])
        db.session.commit()
        with patch('app.routes._build_apartment_overview',wraps=_build_apartment_overview) as build:
            self.assertEqual(self.client.get(f'/apartments?_project={self.project.id}').status_code,200)
        self.assertEqual(build.call_count,20)

    def test_category_stats_query_count_does_not_grow_with_categories(self):
        from sqlalchemy import event
        from app.models import WorkCategory,Task
        from app.services.task_service import category_stats
        self.prepare()
        self.point.point_number='11'
        self.task.status='done'
        db.session.add_all([WorkCategory(name=f'Perf {i}',is_active=True,sort_order=i,work_points=[self.point]) for i in range(12)])
        db.session.add(Task(project=self.second,apartment=self.second.apartments[0],work_point=self.point,description='Other project',status='done',source_uid='other-project-perf'))
        db.session.commit()
        project_id=self.project.id
        statements=[]
        def record(*args):statements.append(args[2])
        event.listen(db.engine,'before_cursor_execute',record)
        try:rows=category_stats(project_id,include_all_completed_statuses=True)
        finally:event.remove(db.engine,'before_cursor_execute',record)
        self.assertEqual(len(statements),3)
        self.assertEqual(len(rows),12)
        self.assertTrue(all(row['total']==1 and row['done']==1 for row in rows))

    def test_slow_requests_are_measured_without_logging_query_or_form_data(self):
        import time
        from flask import g
        @self.app.route('/test-slow-navigation')
        def slow_navigation():
            g.request_started_at=time.perf_counter()-3
            return 'ok'
        self.prepare()
        with self.assertLogs(self.app.logger,level='WARNING') as logs:
            response=self.client.get('/test-slow-navigation?private_value=never_log_me')
        self.assertIn('app;dur=',response.headers['Server-Timing'])
        self.assertIn('slow_request',' '.join(logs.output))
        self.assertNotIn('never_log_me',' '.join(logs.output))
