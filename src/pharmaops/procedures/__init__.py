"""Step 6 DECIDE: the three procedures from ontology/procedures.yaml.

One file per procedure; each YAML step is a method marked ``@step("name")``, and ``run()`` calls them in YAML
order. transfer_checks.py holds the per-check functions shared by validate_transfer and investigate_and_recommend.
"""
