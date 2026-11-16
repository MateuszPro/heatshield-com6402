# Lecturer's Flask test file (source material for AI use log, Andre - Activity 2)

Source: Francis Morrissey's post in the TEAMS-COM6402 2026-27 General channel, 5 November 2026, 12:57. This is the code shown in the screenshot I sent to Claude, which I asked it to explain line by line. Only whitespace was tidied when copying it here (the Teams copy had extra blank lines); the code and comments are the lecturer's.

```python
"""
Automated Testing for a Flask Task Management API

This script uses pytest and Flask's test client to test
the functionality of a REST API.

The tests cover:
1. Retrieving the home page.
2. Retrieving an empty task list.
3. Adding multiple tasks using POST.
4. Checking that task information is stored correctly.
5. Retrieving tasks after adding them.
6. Checking that task IDs are unique.

Run the tests using:
    python -m pytest -v

Note:
The Flask server does not need to be running.
"""

# Import pytest, the Python testing framework.
import pytest

# Import the Flask application and the shared tasks list.
# These are defined in app.py.
from app import app, tasks


# ---------------------------------------------------------
# TEST FIXTURE
# ---------------------------------------------------------

@pytest.fixture
def client():
    """
    Create a Flask test client for each test.

    A fixture provides resources that tests can reuse.

    The test client simulates HTTP requests without
    requiring a running web server.

    Each test begins with an empty task list to prevent
    data from previous tests affecting the results.
    """

    # Enable Flask's testing configuration.
    app.config["TESTING"] = True

    # Remove tasks left over from previous tests.
    tasks.clear()

    # Create a test client.
    with app.test_client() as client:

        # Make the client available to the test function.
        yield client

    # Clean up after the test finishes.
    tasks.clear()


# ---------------------------------------------------------
# TEST 1: GET HOME PAGE
# ---------------------------------------------------------

def test_home(client):
    """
    Verify that the root URL returns the correct message.

    Expected:
    - HTTP status code 200 (OK).
    - JSON containing the message "Hello, World!".
    """

    # Send a GET request to the root URL.
    response = client.get("/")

    # Check that the request was successful.
    assert response.status_code == 200

    # Check that the returned JSON matches expectations.
    assert response.get_json() == {
        "message": "Hello, World!"
    }


# ---------------------------------------------------------
# TEST 2: GET EMPTY TASK LIST
# ---------------------------------------------------------

def test_get_empty_tasks(client):
    """
    Verify that GET /tasks returns an empty list
    when no tasks have been created.

    Expected:
    - HTTP status code 200.
    - JSON containing an empty tasks list.
    """

    # Send a GET request to the tasks endpoint.
    response = client.get("/tasks")

    # Verify that the request succeeded.
    assert response.status_code == 200

    # Verify that no tasks exist.
    assert response.get_json() == {"tasks": []}


# ---------------------------------------------------------
# TEST 3: ADD MULTIPLE TASKS
# ---------------------------------------------------------

def test_add_multiple_tasks(client):
    """
    Verify that multiple tasks can be created
    using a single HTTP POST request.

    Expected:
    - HTTP status code 201 (Created).
    - Three tasks returned in the response.
    - Automatically generated IDs of 1, 2 and 3.
    """

    # Prepare test data containing three tasks.
    new_tasks = [
        {
            "title": "Complete assignment",
            "description": "Finish the Flask API assignment"
        },
        {
            "title": "Review code",
            "description": "Check the application for errors"
        },
        {
            "title": "Test API",
            "description": "Test GET and POST endpoints"
        }
    ]

    # Send all three tasks in one POST request.
    # The json argument automatically converts the
    # Python list to JSON and sets the appropriate header.
    response = client.post("/tasks", json=new_tasks)

    # HTTP 201 indicates that resources were created.
    assert response.status_code == 201

    # Convert the JSON response into a Python dictionary.
    data = response.get_json()

    # Verify that three tasks were created.
    assert len(data["tasks"]) == 3

    # Verify that task IDs were generated correctly.
    assert data["tasks"][0]["id"] == 1
    assert data["tasks"][1]["id"] == 2
    assert data["tasks"][2]["id"] == 3


# ---------------------------------------------------------
# TEST 4: VERIFY TASK CONTENTS
# ---------------------------------------------------------

def test_task_contents(client):
    """
    Verify that a newly created task retains
    its original title and description.

    Expected:
    - HTTP status code 201.
    - Correct title and description in the response.
    """

    # Prepare one task in a list.
    # The API expects an array, even for a single task.
    new_tasks = [
        {
            "title": "Finish report",
            "description": "Complete the weekly report"
        }
    ]

    # Submit the task to the API.
    response = client.post("/tasks", json=new_tasks)

    # Verify successful creation.
    assert response.status_code == 201

    # Extract the first task from the response.
    task = response.get_json()["tasks"][0]

    # Verify that the information was stored correctly.
    assert task["title"] == "Finish report"
    assert task["description"] == "Complete the weekly report"


# ---------------------------------------------------------
# TEST 5: RETRIEVE TASKS AFTER POST
# ---------------------------------------------------------

def test_get_tasks_after_post(client):
    """
    Verify that tasks created using POST can
    subsequently be retrieved using GET.

    This tests the interaction between two endpoints.

    Expected:
    - Two tasks appear in GET /tasks.
    - Their titles match the submitted data.
    """

    # Create two tasks.
    new_tasks = [
        {
            "title": "Task A",
            "description": "First task"
        },
        {
            "title": "Task B",
            "description": "Second task"
        }
    ]

    # Add the tasks through the POST endpoint.
    client.post("/tasks", json=new_tasks)

    # Retrieve all tasks through the GET endpoint.
    response = client.get("/tasks")

    # Verify that GET was successful.
    assert response.status_code == 200

    # Extract the JSON response.
    data = response.get_json()

    # Check that both tasks were stored.
    assert len(data["tasks"]) == 2

    # Verify the titles.
    assert data["tasks"][0]["title"] == "Task A"
    assert data["tasks"][1]["title"] == "Task B"


# ---------------------------------------------------------
# TEST 6: VERIFY UNIQUE TASK IDs
# ---------------------------------------------------------

def test_unique_ids_across_requests(client):
    """
    Verify that each task receives a unique ID,
    even when tasks are created in separate requests.

    Expected:
    - Task IDs are 1, 2 and 3.
    - No duplicate IDs exist.
    """

    # First POST request: create one task.
    client.post("/tasks", json=[
        {
            "title": "Task A",
            "description": "First"
        }
    ])

    # Second POST request: create two more tasks.
    client.post("/tasks", json=[
        {
            "title": "Task B",
            "description": "Second"
        },
        {
            "title": "Task C",
            "description": "Third"
        }
    ])

    # Retrieve the complete list of tasks.
    response = client.get("/tasks")

    all_tasks = response.get_json()["tasks"]

    # Extract all IDs into a separate list.
    ids = [task["id"] for task in all_tasks]

    # Verify that IDs are sequential.
    assert ids == [1, 2, 3]

    # A set contains only unique values.
    # If the list and set have equal lengths,
    # there are no duplicate IDs.
    assert len(ids) == len(set(ids))
```
