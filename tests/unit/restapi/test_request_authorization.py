"""Authentication and isolation using Flask-SQLAlchemy's real session lifecycle."""

import pytest
from flask import Flask
from flask_login import LoginManager

from dioptra.restapi.authorization.decorators import authenticated
from dioptra.restapi.db import db
from dioptra.restapi.db.models import User


@pytest.fixture
def authenticated_app():
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY="test", TESTING=True, SQLALCHEMY_DATABASE_URI="sqlite://"
    )
    db.init_app(app)
    manager = LoginManager(app)
    manager.user_loader(lambda user_id: db.session.get(User, int(user_id)))
    with app.app_context():
        db.create_all()
        user = User("request_actor", "hash")
        other = User("other_actor", "hash")
        db.session.add_all([user, other])
        db.session.commit()
        actor_ids = (user.user_id, other.user_id)

    @app.get("/actor")
    @authenticated
    def protected():
        auth = db.session.info.get("authorizer")
        return {"actor": auth.user_id if auth else None}

    @app.get("/failure")
    @authenticated
    def failure():
        db.session.get(User, actor_ids[0]).username = "uncommitted"
        db.session.flush()
        raise RuntimeError("failed endpoint")

    yield app, actor_ids
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.mark.parametrize("fail", [False, True])
def test_app_context_teardown_rolls_back_and_isolates_actors(authenticated_app, fail):
    app, actor_ids = authenticated_app
    client = app.test_client()
    with client.session_transaction() as cookie:
        cookie["_user_id"] = str(actor_ids[0])
        cookie["_fresh"] = True
    if fail:
        with pytest.raises(RuntimeError, match="failed endpoint"):
            client.get("/failure")
    else:
        response = client.get("/actor")
        assert response.status_code == 200
        assert response.json == {"actor": actor_ids[0]}
    with app.app_context():
        assert "authorizer" not in db.session.info
        assert db.session.get(User, actor_ids[0]).username == "request_actor"
    # A subsequent request can bind a different actor without inheriting state.
    with client.session_transaction() as cookie:
        cookie["_user_id"] = str(actor_ids[1])
    assert client.get("/actor").json == {"actor": actor_ids[1]}
