# Temporary, intentionally failing CI verification test.
# This branch is for proving that GitHub Actions reports a failed pytest job.
# DO NOT MERGE THIS TEST INTO MAIN.


def test_intentional_ci_failure_is_reported():
    assert False, "Intentional failure: verifying GitHub Actions fails when pytest fails"
