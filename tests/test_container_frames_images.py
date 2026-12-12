import unittest

from app.models.runner_container import RunnerContainer, RunnerContainerFrame, RunnerContainerImage
from app.schemas.container import WorkerContainerItem, WorkerImageItem
from app.services.container_service import ContainerService
from tests.test_concurrency_watchdog import Fixture


def item(name, **kw):
    return WorkerContainerItem(name=name, state=kw.pop("state", "running"), **kw)


def image(tag, **kw):
    return WorkerImageItem(tag=tag, **kw)


class ContainerFrameTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.svc = ContainerService(self.db)
        self.svc.report(self.runner, [item("c1"), item("c2")], replace=False)
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_frame_is_stored_per_container_and_overwritten(self):
        self.assertTrue(self.svc.store_frame(self.runner, "c1", b"one", "image/jpeg"))
        self.assertTrue(self.svc.store_frame(self.runner, "c2", b"two", "image/jpeg"))
        self.assertTrue(self.svc.store_frame(self.runner, "c1", b"three", "image/jpeg"))
        self.assertEqual(self.db.query(RunnerContainerFrame).count(), 2)  # um por container, sem acumular
        rows = {r["name"]: r for r in self.svc.list()["items"]}
        self.assertTrue(rows["c1"]["has_frame"] and rows["c2"]["has_frame"])
        c1 = self.db.query(RunnerContainer).filter_by(name="c1").one()
        self.assertEqual(bytes(self.svc.get_frame(c1.id).image), b"three")

    def test_unknown_removed_empty_or_huge_frames_are_refused(self):
        self.assertFalse(self.svc.store_frame(self.runner, "nao-existe", b"x", "image/jpeg"))
        self.assertFalse(self.svc.store_frame(self.runner, "c1", b"", "image/jpeg"))
        self.assertFalse(self.svc.store_frame(self.runner, "c1", b"x" * (400 * 1024), "image/jpeg"))
        self.svc.report(self.runner, [item("c2", state="removed")], replace=False)
        self.assertFalse(self.svc.store_frame(self.runner, "c2", b"x", "image/jpeg"))

    def test_frame_of_another_runner_container_is_refused(self):
        other = self.f.runner("r2", "HOST2")
        self.assertFalse(self.svc.store_frame(other, "c1", b"x", "image/jpeg"))

    def test_frame_is_deleted_when_container_is_destroyed(self):
        self.svc.store_frame(self.runner, "c1", b"x", "image/jpeg")
        self.db.commit()
        self.svc.report(self.runner, [item("c1", state="removed")], replace=False)
        self.assertEqual(self.db.query(RunnerContainerFrame).count(), 0)
        self.assertFalse(self.svc.list(scope="removed")["items"][0]["has_frame"])

    def test_frame_is_deleted_when_worker_restart_replaces_the_list(self):
        self.svc.store_frame(self.runner, "c1", b"x", "image/jpeg")
        self.db.commit()
        self.svc.report(self.runner, [], replace=True)
        self.assertEqual(self.db.query(RunnerContainerFrame).count(), 0)

    def test_list_does_not_carry_the_image_bytes(self):
        self.svc.store_frame(self.runner, "c1", b"x", "image/jpeg")
        keys = set(self.svc.list()["items"][0])
        self.assertNotIn("image_bytes", keys)
        self.assertIn("frame_at", keys)


class ContainerImageTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.svc = ContainerService(self.db)

    def tearDown(self):
        self.db.close()

    def test_report_creates_updates_and_drops_missing(self):
        self.svc.report_images(self.runner, [image("a:1", size_mb=100), image("b:1", size_mb=50)])
        self.svc.report_images(self.runner, [image("a:1", size_mb=120)])
        rows = {r.tag: r for r in self.db.query(RunnerContainerImage).all()}
        self.assertEqual(set(rows), {"a:1"})  # b sumiu do servidor
        self.assertEqual(rows["a:1"].size_mb, 120)

    def test_removal_request_is_returned_only_when_image_is_not_in_use(self):
        self.svc.report_images(self.runner, [image("a:1"), image("b:1")])
        for row in self.db.query(RunnerContainerImage).all():
            row.remove_requested = True
        self.db.flush()
        _, remove = self.svc.report_images(self.runner, [image("a:1", in_use=True), image("b:1")])
        self.assertEqual(remove, ["b:1"])  # a está em uso: não é pedida

    def test_list_sums_size_and_has_no_secret_fields(self):
        self.svc.report_images(self.runner, [image("a:1", size_mb=100.5), image("b:1", size_mb=50)])
        result = self.svc.list_images()
        self.assertEqual(result["total_size_mb"], 150.5)
        self.assertFalse(set(result["items"][0]) & {"token", "env", "command", "password"})

    def test_images_of_two_runners_do_not_mix(self):
        other = self.f.runner("r2", "HOST2")
        self.svc.report_images(self.runner, [image("a:1")])
        self.svc.report_images(other, [image("a:1"), image("z:1")])
        self.svc.report_images(self.runner, [])
        self.assertEqual({r.tag for r in self.db.query(RunnerContainerImage).filter_by(runner_id=other.id)}, {"a:1", "z:1"})
        self.assertEqual(len(self.svc.list_images(runner_id=self.runner.id)["items"]), 0)


class ContainerImageApiTests(unittest.TestCase):
    def setUp(self):
        from app.api.v1 import containers as api
        from app.core.exceptions import NotFoundException, ValidationException

        self.api, self.NotFound, self.Invalid = api, NotFoundException, ValidationException
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.svc = ContainerService(self.db)

    def tearDown(self):
        self.db.close()

    def test_remove_marks_request_and_second_call_is_a_no_op(self):
        self.svc.report_images(self.runner, [image("a:1")])
        self.db.commit()
        row = self.db.query(RunnerContainerImage).one()
        self.assertTrue(self.api.remove_image(row.id, self.db, self.f.user).requested)
        self.assertFalse(self.api.remove_image(row.id, self.db, self.f.user).requested)

    def test_remove_refuses_image_in_use_and_unknown(self):
        self.svc.report_images(self.runner, [image("a:1", in_use=True)])
        self.db.commit()
        row = self.db.query(RunnerContainerImage).one()
        with self.assertRaises(self.Invalid):
            self.api.remove_image(row.id, self.db, self.f.user)
        with self.assertRaises(self.NotFound):
            self.api.remove_image(999999, self.db, self.f.user)

    def test_screen_returns_frame_or_404(self):
        self.svc.report(self.runner, [item("c1")], replace=False)
        self.db.commit()
        row = self.db.query(RunnerContainer).one()
        with self.assertRaises(self.NotFound):
            self.api.container_screen(row.id, self.db, self.f.user)  # ainda sem quadro
        self.svc.store_frame(self.runner, "c1", b"jpegbytes", "image/jpeg")
        self.db.commit()
        response = self.api.container_screen(row.id, self.db, self.f.user)
        self.assertEqual(response.body, b"jpegbytes")
        self.assertEqual(response.media_type, "image/jpeg")
        self.assertEqual(response.headers["cache-control"], "no-store")


if __name__ == "__main__":
    unittest.main()
