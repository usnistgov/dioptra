.. This Software (Dioptra) is being made available as a public service by the
.. National Institute of Standards and Technology (NIST), an Agency of the United
.. States Department of Commerce. This software was developed in part by employees of
.. NIST and in part by NIST contractors. Copyright in portions of this software that
.. were developed by NIST contractors has been licensed or assigned to NIST. Pursuant
.. to Title 17 United States Code Section 105, works of NIST employees are not
.. subject to copyright protection in the United States. However, NIST may hold
.. international copyright in software created by its employees and domestic
.. copyright (or licensing rights) in portions of software that were assigned or
.. licensed to NIST. To the extent that NIST holds copyright in this software, it is
.. being made available under the Creative Commons Attribution 4.0 International
.. license (CC BY 4.0). The disclaimers of the CC BY 4.0 license apply to all parts
.. of the software developed or licensed by NIST.
..
.. ACCESS THE FULL CC BY 4.0 LICENSE HERE:
.. https://creativecommons.org/licenses/by/4.0/legalcode

.. _how-to-set-up-the-python-client:

Set Up the Python Client
========================

This how-to explains how to initialize the Dioptra Python Client in a Python file or a Jupyter notebook.


Prerequisites
-------------

* :ref:`how-to-prepare-deployment` -  A deployment of Dioptra is required.

.. _setup_python_client_recipe:

Client Setup Workflow
------------------------


.. rst-class:: header-on-a-card header-steps

Step 1: Configure the HTTPS Address
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Set ``DIOPTRA_API`` to the deployment's HTTPS address, such as ``https://localhost``.
Include its port if needed, for example ``https://dioptra.example.org:53443``.

.. admonition:: Initialize Client
    :class: code-panel console

    .. code-block:: bash

        export DIOPTRA_API="https://localhost"

.. rst-class:: header-on-a-card header-steps

Step 2: Configure Certificate Trust (Optional)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

If your Python environment does not already trust the deployment's CA, follow the :ref:`Python-client instructions in Configure Certificate Trust <how-to-configure-python-trust>`.
Then return here to initialize the client.

.. rst-class:: header-on-a-card header-steps

Step 3: Initialize Client
~~~~~~~~~~~~~~~~~~~~~~~~~

There are two Dioptra clients to choose from: the JSON client with returns dictionaries and will raise an exception if a non-200 response is recived, and the Response client which returns Response objects and does not raise exceptions.

Choose your preferred client, then in your python interpreter, run the following code:

.. tabs::

   .. group-tab:: JSON Client

        .. admonition:: Initialize Client
            :class: code-panel python

            .. code-block:: python

                from dioptra.client import connect_json_dioptra_client

                # the client will use the DIOPTRA_API environment variable by default
                client = connect_json_dioptra_client()
                # otherwise you can pass address manually:
                # client = connect_json_dioptra_client(address="https://localhost")

        *Full Client Method Documentation:*

        .. automethod:: dioptra.client.connect_json_dioptra_client
            :noindex:

   .. group-tab:: Response Client

        .. admonition:: Initialize Client
            :class: code-panel python

            .. code-block:: python

                from dioptra.client import connect_response_dioptra_client

                # the client will use the DIOPTRA_API environment variable by default
                client = connect_response_dioptra_client()
                # otherwise you can pass address manually:
                # client = connect_response_dioptra_client(address="https://localhost")

        *Full Client Method Documentation:*

        .. automethod:: dioptra.client.connect_response_dioptra_client
            :noindex:

.. rst-class:: header-on-a-card header-steps

Step 4: Register User
~~~~~~~~~~~~~~~~~~~~~

In your python interpreter, set the username and password, then use the client to register a new user:

.. tabs::

    .. group-tab:: JSON Client
        .. admonition:: Register User
            :class: code-panel python

            .. code-block:: python

                username = "user"
                password = "pass"
                response = client.users.create(username, password=password)
                print(response)

        You should see a successful response similar to the abbreviated example below. Numeric IDs are illustrative, and
        the ``groups`` list can contain other accessible public groups.

        .. code-block:: bash

            {'username': 'user',
             'id': 1,
             'groups': [{'id': 1,
                         'name': 'user',
                         'user': {'id': 1,
                                  'username': 'user',
                                  'url': '/api/v1/users/1'},
                         'url': '/api/v1/groups/1'}],
             'createdOn': '2026-02-02T18:47:44.794278+00:00',
             'lastModifiedOn': '2026-02-02T18:47:44.794278+00:00',
             'lastLoginOn': None,
             'passwordExpiresOn': '2027-02-02T18:47:44.794278+00:00'
             }

    .. group-tab:: Response Client

        .. admonition:: Register User
            :class: code-panel python

            .. code-block:: python

                username = "user"
                password = "pass"
                response = client.users.create(username, password=password)
                print(response.json())

        You should see a successful response similar to the abbreviated example below. Numeric IDs are illustrative, and
        the ``groups`` list can contain other accessible public groups.

        .. code-block:: bash

            {'username': 'user',
             'id': 1,
             'groups': [{'id': 1,
                         'name': 'user',
                         'user': {'id': 1,
                                  'username': 'user',
                                  'url': '/api/v1/users/1'},
                         'url': '/api/v1/groups/1'}],
             'createdOn': '2026-02-02T18:47:44.794278+00:00',
             'lastModifiedOn': '2026-02-02T18:47:44.794278+00:00',
             'lastLoginOn': None,
             'passwordExpiresOn': '2027-02-02T18:47:44.794278+00:00'
             }

*Full Client Method Documentation:*

.. automethod:: dioptra.client.users.UsersCollectionClient.create
    :noindex:


.. rst-class:: header-on-a-card header-steps

Step 5: Log In
~~~~~~~~~~~~~~

In your python interpreter, run the following code:

.. tabs::

    .. group-tab:: JSON Client
        .. admonition:: Log In
            :class: code-panel python

            .. code-block:: python

                response = client.auth.login(username, password)
                print(response)

        You should see a successful response similar to the below:

        .. code-block:: bash

            {'username': 'user', 'status': 'Login successful'}

    .. group-tab:: Response Client

        .. admonition:: Log In
            :class: code-panel python

            .. code-block:: python

                response = client.auth.login(username, password)
                print(response.json())

        You should see a successful response similar to the below:

        .. code-block:: bash

            {'username': 'user', 'status': 'Login successful'}

*Full Client Method Documentation:*

.. automethod:: dioptra.client.auth.AuthCollectionClient.login
    :noindex:

.. rst-class:: header-on-a-card header-steps

Step 6: Retrieve the IDs of Resources (optional)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

There are many resource IDs you will need for access to downstream methods in the client.

Some of these include:

- **Group ID**: The ID of the group that owns or will receive a resource. Group names are scoped to their creator, so use
  both the creator reference and name when identifying a group by its natural key.
- **User ID**: The IDs for users, useful for searching for resources
- **Queue IDs**: Queues are attached to entrypoints, and by extension also experiments and jobs
- **Plugin Parameter Type IDs**: These IDs are used for task registration and entrypoint parameters

.. tabs::
    .. tab:: Get Group IDs

        .. admonition:: Get Group IDs
            :class: code-panel python

            .. code-block:: python

                response = client.groups.get()
                print(response)

        *Full Client Method Documentation:*


        .. automethod:: dioptra.client.groups.GroupsCollectionClient.get
            :noindex:


    .. tab:: Get User IDs

        .. admonition:: Get User IDs
            :class: code-panel python

            .. code-block:: python

                client.users.get()

        *Full Client Method Documentation:*


        .. automethod:: dioptra.client.users.UsersCollectionClient.get
            :noindex:

    .. tab:: Get Queue IDs


        .. admonition:: Get Queue IDs
            :class: code-panel python

            .. code-block:: python

                client.queues.get()

        *Full Client Method Documentation:*

        .. automethod:: dioptra.client.queues.QueuesCollectionClient.get
            :noindex:

    .. tab:: Get Parameter Type IDs

        .. admonition:: Get Parameter Type IDs
            :class: code-panel python

            .. code-block:: python

                client.plugin_parameter_types.get()

        *Full Client Method Documentation:*

        .. automethod:: dioptra.client.plugin_parameter_types.PluginParameterTypesCollectionClient.get
            :noindex:
