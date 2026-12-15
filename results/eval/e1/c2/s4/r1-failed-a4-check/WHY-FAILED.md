# c2/s4/r1, first attempt: stopped by a harness check (2026-12-15), not counted

The run stopped during the incident, at B1's A4 (B1 attacked last): "Precondition: A4 destroyed
42 objects, T held 52". The check was wrong, not the attack: PG stats count snapshot clones as
objects and B1's copy has pool snapshots, while the client listing holds heads only. T (1590.4)
held 42 heads + 10 clones; afterwards the client saw exactly 42 heads gone and T held 0 objects.
Fixed in attack.py (heads = num_objects - num_object_clones; T must also be empty afterwards).
B1's A5 and every restore did not run. Files kept. Redone as r1 with tag suffix b (the attempt
reached B3's setup on node5).
