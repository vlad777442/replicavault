# r1 (tag c1r1b): intervention during B3 setup

During this run's wait for B3's first checkpoints (from 2026-12-09 02:05:45Z), node5's B3
scheduler was blocked by a CephFS sync of the previous attempt's directory (/c1r1/b3q/a1),
which hung uninterruptibly on a ceph-fuse mount of the primary's filesystem that setup had
removed and recreated. No B3 checkpoint of any kind was taken while it was blocked.

At about 02:25Z I deployed the fixed b3-cephfs-checkpoint.py and b3-scheduler.py to node5,
killed the stale read-only ceph-fuse client of the primary (node5's own mount untouched) and
restarted the scheduler. The six CephFS first checkpoints followed at 02:27:58-02:28:04Z;
the driver recorded b3_first_checkpoints at 02:28:12Z. The attack and the B3 checkpoint
analysis start after that event, as in every run; the only effect is a later first
checkpoint, which the driver's measured recovery point already reflects.

At about 02:40Z, still before the attack, node5's checkpoint script was replaced again
(mount the primary per sync; see commit). Not exercised by a sync of this run before the
attack except through the scheduler's normal schedule.
