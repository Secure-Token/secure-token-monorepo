# bugfix-repo

Fixture for the DEBUG capability journey: `page_count` has an off-by-one (floor instead of ceiling division),
so `test_partial_last_page_needs_its_own_page` fails. Run: `python -m unittest discover -s tests -t .`
