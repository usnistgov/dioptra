# This Software (Dioptra) is being made available as a public service by the
# National Institute of Standards and Technology (NIST), an Agency of the United
# States Department of Commerce. This software was developed in part by employees of
# NIST and in part by NIST contractors. Copyright in portions of this software that
# were developed by NIST contractors has been licensed or assigned to NIST. Pursuant
# to Title 17 United States Code Section 105, works of NIST employees are not
# subject to copyright protection in the United States. However, NIST may hold
# international copyright in software created by its employees and domestic
# copyright (or licensing rights) in portions of software that were assigned or
# licensed to NIST. To the extent that NIST holds copyright in this software, it is
# being made available under the Creative Commons Attribution 4.0 International
# license (CC BY 4.0). The disclaimers of the CC BY 4.0 license apply to all parts
# of the software developed or licensed by NIST.
#
# ACCESS THE FULL CC BY 4.0 LICENSE HERE:
# https://creativecommons.org/licenses/by/4.0/legalcode

import io
import tarfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO, List

import pytest
import sqlalchemy
from faker import Faker
from flask import Flask, g
from flask.testing import FlaskClient
from injector import Binder, Injector
from mlflow.tracking import set_tracking_uri
from redis import Redis
from requests import ConnectionError
from requests import Session as RequestsSession
from sqlalchemy.orm import Session as DBSession

from dioptra.client.base import DioptraResponseProtocol
from dioptra.client.client import DioptraClient
from dioptra.restapi.bootstrap import JobRunStoreConfiguration
from dioptra.restapi.db import db as restapi_db
from dioptra.restapi.db.repository.artifacts import ArtifactRepository
from dioptra.restapi.db.repository.drafts import DraftsRepository
from dioptra.restapi.db.repository.entrypoints import EntrypointRepository
from dioptra.restapi.db.repository.experiments import ExperimentRepository
from dioptra.restapi.db.repository.groups import GroupRepository
from dioptra.restapi.db.repository.jobs import JobRepository
from dioptra.restapi.db.repository.plugins import PluginRepository
from dioptra.restapi.db.repository.queues import QueueRepository
from dioptra.restapi.db.repository.types import TypeRepository
from dioptra.restapi.db.repository.users import UserRepository
from dioptra.restapi.db.repository.utils import DeletionPolicy, ExistenceResult
from dioptra.restapi.db.unit_of_work import UnitOfWork
from dioptra.restapi.key_file import initialize_key
from dioptra.restapi.request_scope import request

from .lib import db as libdb
from .lib.client import DioptraFlaskClientSession


@pytest.fixture
def task_plugin_archive():
    archive_fileobj: BinaryIO = io.BytesIO()

    with (
        tarfile.open(fileobj=archive_fileobj, mode="w:gz") as f,
        io.BytesIO(initial_bytes=b"# init file") as f_init,
        io.BytesIO(initial_bytes=b"# plugin module") as f_plugin_module,
    ):
        tarinfo_init = tarfile.TarInfo(name="new_plugin_module/__init__.py")
        tarinfo_init.size = len(f_init.getbuffer())
        f.addfile(tarinfo=tarinfo_init, fileobj=f_init)

        tarinfo_plugin_module = tarfile.TarInfo(
            name="new_plugin_module/plugin_module.py"
        )
        tarinfo_plugin_module.size = len(f_plugin_module.getbuffer())
        f.addfile(tarinfo=tarinfo_plugin_module, fileobj=f_plugin_module)

    archive_fileobj.seek(0)
    yield archive_fileobj
    archive_fileobj.close()


@pytest.fixture(scope="session")
def dependency_modules() -> List[Any]:
    from mlflow import MlflowClient

    from dioptra.restapi.bootstrap import (
        JobRunStoreModule,
        PasswordServiceModule,
        RQServiceConfiguration,
        RQServiceV1Module,
        _bind_password_service_configuration,
    )

    from .lib.mock_mlflow import MockMlflowClient

    def _bind_rq_service_configuration(binder: Binder) -> None:
        configuration: RQServiceConfiguration = RQServiceConfiguration(
            redis=Redis.from_url("redis://"),
        )

        binder.bind(
            interface=RQServiceConfiguration,
            to=configuration,
            scope=request,
        )

    def _bind_job_run_store_configuration(binder: Binder):
        binder.bind(interface=MlflowClient, to=MockMlflowClient(), scope=request)
        binder.bind(
            JobRunStoreConfiguration,
            to=JobRunStoreConfiguration(
                tracking_uri="file:///unused-fixture-mlruns",
                artifact_base_uri="s3://dioptra-fixtures/outputs",
            ),
        )

    def configure(binder: Binder) -> None:
        _bind_password_service_configuration(binder)
        _bind_rq_service_configuration(binder)
        _bind_job_run_store_configuration(binder)

    return [
        configure,
        PasswordServiceModule,
        RQServiceV1Module,
        JobRunStoreModule,
    ]


@pytest.fixture(scope="session")
def dependency_injector(dependency_modules: List[Any]) -> Injector:
    return Injector(dependency_modules)


@pytest.fixture(scope="function")
def db_session(flask_app: Flask) -> DBSession:
    with flask_app.app_context():
        # following the recipe as described here:
        # https://docs.sqlalchemy.org/en/20/orm/session_transaction.html
        # append the reference below to get to the exact location
        #  #joining-a-session-into-an-external-transaction-such-as-for-test-suites
        """Creates a new database session for each test function."""
        connection = restapi_db.engine.connect()
        transaction = connection.begin()

        DBSession = sqlalchemy.orm.sessionmaker(
            connection, join_transaction_mode="create_savepoint"
        )

        with DBSession() as session:
            old = restapi_db.session
            restapi_db.session = session

            try:
                yield session
            finally:
                restapi_db.session = old

        transaction.rollback()
        connection.close()


@pytest.fixture(scope="session")
def signing_key_file(tmp_path_factory) -> Path:
    """Supply one protected temporary key to successful application fixtures.

    The real reader validates this caller-owned file. Component tests do not
    acquire a key unless they construct a complete application.
    """
    directory = tmp_path_factory.mktemp("restapi-key").resolve()
    path = directory / "secret-key"
    initialize_key(path, development=True)
    return path


@pytest.fixture(scope="session")
def app_factory(
    dependency_modules: List[Any], signing_key_file: Path
) -> Callable[..., Flask]:
    """Build API applications with shared test dependencies and explicit mode/overrides.

    The caller owns database setup and teardown. Authentication remains enabled
    unless LOGIN_DISABLED is explicitly requested by a configuration-specific test.
    """
    from dioptra.restapi import create_app

    def build(mode: str = "dev", **overrides: Any) -> Flask:
        """Return an application using isolated database/backend settings.

        Args:
            mode: Explicit dev or prod configuration to resolve.
            overrides: Settings to merge with the shared test defaults.

        Returns:
            Flask application with no schema created and no service started.
        """
        settings = {
            "SECRET_KEY_FILE": signing_key_file,
            "TESTING": True,
            "LOGIN_DISABLED": False,
            "SESSION_PROTECTION": None,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "MLFLOW_TRACKING_URI": "file:///unused-fixture-mlruns",
            "DIOPTRA_ARTIFACT_BASE_URI": "s3://dioptra-fixtures/outputs",
            "RQ_REDIS_URI": "redis://",
        }
        settings.update(overrides)
        injector = Injector(dependency_modules)
        injector.binder.bind(
            JobRunStoreConfiguration,
            to=JobRunStoreConfiguration(
                tracking_uri=settings["MLFLOW_TRACKING_URI"],
                artifact_base_uri=settings["DIOPTRA_ARTIFACT_BASE_URI"],
            ),
        )
        return create_app(mode, injector=injector, overrides=settings)

    return build


@pytest.fixture(scope="session")
def flask_app(app_factory) -> Iterator[Flask]:
    app = app_factory("dev")

    with app.app_context():
        # sqlite specific fix, see:
        # https://docs.sqlalchemy.org/en/20/dialects/sqlite.html
        @sqlalchemy.event.listens_for(restapi_db.engine, "connect")
        def do_connect(dbapi_connection, connection_record):
            # disable sqlite3's emitting of the BEGIN statement entirely.
            dbapi_connection.isolation_level = None

        @sqlalchemy.event.listens_for(restapi_db.engine, "begin")
        def do_begin(conn):
            # emit our own BEGIN.   sqlite3 still emits COMMIT/ROLLBACK correctly
            conn.exec_driver_sql("BEGIN")

        restapi_db.drop_all()
        restapi_db.create_all()
        libdb.setup_ontology(restapi_db.session())

    yield app

    with app.app_context():
        restapi_db.drop_all()
        restapi_db.session.commit()


@pytest.fixture(scope="function")
def client(flask_app: Flask, db_session: DBSession) -> FlaskClient:
    # Each API request gets a fresh identity map while retaining the fixture's
    # outer rollback transaction. Client identity is established by explicit login.
    request_sessions = []
    original_session = restapi_db.session

    def open_request_session():
        session = DBSession(
            bind=db_session.connection(), join_transaction_mode="create_savepoint"
        )
        request_sessions.append(session)
        restapi_db.session = session
        g.pop("_login_user", None)

    def close_request_session(error):
        if request_sessions:
            request_sessions.pop().close()
            restapi_db.session = request_sessions[-1] if request_sessions else original_session
            # Release the fixture savepoint around the completed request, just
            # as legacy services commit it. Later unrelated service rollbacks
            # must not undo earlier successful requests.
            if not request_sessions:
                db_session.commit()
            g.pop("_login_user", None)

    before = flask_app.before_request_funcs.setdefault(None, [])
    teardown = flask_app.teardown_request_funcs.setdefault(None, [])
    before.insert(0, open_request_session)
    # Close last so endpoint teardown handlers can still use the request session.
    teardown.insert(0, close_request_session)
    try:
        with flask_app.test_client() as client:
            yield client
    finally:
        before.remove(open_request_session)
        teardown.remove(close_request_session)
        restapi_db.session = original_session


@pytest.fixture
def dioptra_client(client: FlaskClient) -> DioptraClient[DioptraResponseProtocol]:
    return DioptraClient[DioptraResponseProtocol](DioptraFlaskClientSession(client))


@pytest.fixture
def anonymous_client(client, flask_app):
    """A separate cookie jar for intentionally unauthenticated requests."""
    return flask_app.test_client()


@pytest.fixture
def actor_session(db_session, flask_app):
    """Open an isolated actor-bound context for direct service/repository calls."""
    from contextlib import contextmanager

    from flask_login import login_user

    from dioptra.restapi.authorization.authorizer import bind_authorizer
    from dioptra.restapi.db.models import User

    @contextmanager
    def open_session(user_id):
        original = restapi_db.session
        with DBSession(
            bind=db_session.connection(), join_transaction_mode="create_savepoint"
        ) as session:
            bind_authorizer(session, user_id)
            restapi_db.session = session
            try:
                with flask_app.test_request_context():
                    login_user(session.get(User, user_id))
                    yield session
            finally:
                session.rollback()
                restapi_db.session = original
        db_session.expire_all()

    return open_session


@pytest.fixture(autouse=True)
def create_mlruns(tmp_path):
    path = Path(tmp_path / "mlruns")
    path.mkdir()
    set_tracking_uri(path)


def wait_for_healthcheck_success(client: RequestsSession, timeout: int = 10) -> None:
    """Wait for the healthcheck endpoint to return a successful response.

    Args:
        client: A Requests session client.
        timeout: The maximum number of seconds to wait for the healthcheck endpoint to
            return a successful response.

    Raises:
        TimeoutError: If the healthcheck endpoint does not return a successful response
            within the specified timeout.
    """

    class StubResponse(object):
        """Stubbed response to use when the client experiences a connection error."""

        def json(self) -> str:
            """Return an empty string."""
            return ""

    healthcheck_url = "http://localhost:5000/health"
    time_elapsed = 0

    try:
        healthcheck = client.get(healthcheck_url)

    except ConnectionError:
        healthcheck = StubResponse()

    time_start = time.time()

    while healthcheck.json() != "healthy":
        if time_elapsed > timeout:
            raise TimeoutError("Healthcheck failed to return healthy status")

        time.sleep(0.1)

        try:
            healthcheck = client.get(healthcheck_url)

        except ConnectionError:
            healthcheck = StubResponse()

        time_elapsed = time.time() - time_start


@pytest.fixture
def fake_data(faker: Faker) -> libdb.FakeData:
    return libdb.FakeData(faker)


@pytest.fixture
def account(db_session: DBSession, fake_data: libdb.FakeData) -> libdb.FakeAccount:
    new_account = fake_data.account()
    db_session.add(new_account.user)
    db_session.add(new_account.group)
    db_session.commit()
    return new_account


@pytest.fixture(
    params=list(DeletionPolicy),
    ids=[dp.name.lower() for dp in DeletionPolicy],
)
def deletion_policy(request):
    """

    A simple parameterized fixture that makes it easy to combine all deletion
    policy values with other things in a parameterized unit test.  This just
    produces the DeletionPolicy enum values.
    """
    return request.param


@pytest.fixture(
    params=list(ExistenceResult), ids=[e.name.lower() for e in ExistenceResult]
)
def existence_status(request):
    """

    A simple parameterized fixture that makes it easy to combine all status
    values (ExistenceResult's) with other things in a parameterized unit test.
    This just produces the ExistenceResult enum values.
    """
    return request.param


@pytest.fixture
def group_repo(db_session: DBSession, repository_validation) -> GroupRepository:
    repo = GroupRepository(db_session)

    return repo


@pytest.fixture
def user_repo(db_session: DBSession, repository_validation) -> UserRepository:
    repo = UserRepository(db_session)

    return repo


@pytest.fixture
def repository_validation(db_session):
    """Isolate DAL invariant tests that intentionally construct invalid records.

    API fixtures and authorization tests do not request this exemption. Their
    resource operations use authenticated requests or actor-bound sessions.
    """
    db_session.info["trusted_setup"] = True
    try:
        yield
    finally:
        db_session.info.pop("trusted_setup", None)


@pytest.fixture
def queue_repo(db_session: DBSession, repository_validation) -> QueueRepository:
    repo = QueueRepository(db_session)

    return repo


@pytest.fixture
def drafts_repo(db_session: DBSession, repository_validation) -> DraftsRepository:
    repo = DraftsRepository(db_session)

    return repo


@pytest.fixture
def experiment_repo(
    db_session: DBSession, repository_validation
) -> ExperimentRepository:
    repo = ExperimentRepository(db_session)

    return repo


@pytest.fixture
def type_repo(db_session: DBSession, repository_validation) -> TypeRepository:
    repo = TypeRepository(db_session)

    return repo


@pytest.fixture
def entrypoint_repo(
    db_session: DBSession, repository_validation
) -> EntrypointRepository:
    repo = EntrypointRepository(db_session)

    return repo


@pytest.fixture
def plugin_repo(db_session: DBSession, repository_validation) -> PluginRepository:
    repo = PluginRepository(db_session)

    return repo


@pytest.fixture
def job_repo(db_session: DBSession, repository_validation) -> JobRepository:
    repo = JobRepository(db_session)

    return repo


@pytest.fixture
def artifact_repo(db_session: DBSession, repository_validation) -> ArtifactRepository:
    repo = ArtifactRepository(db_session)

    return repo


@pytest.fixture
def uow(db_session: DBSession, dependency_injector: Injector) -> UnitOfWork:
    return dependency_injector.get(UnitOfWork)
