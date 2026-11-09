# ReplicaVault Threat Model Review: Findings and a Proposed Revision (Ceph v19.2.3)

The biggest change to your threat model: in a default cephadm deployment, an attacker who has client.admin but not root can already get root. Ceph's own documentation shows the orchestrator's SSH private key being read back with `ceph config-key get mgr/cephadm/ssh_identity_key`, and cephadm logs in as root by default. So "Ceph admin ≠ host root" is false unless you add hardening and make that hardening a stated precondition. The second biggest change: the ransomware behavior that dominates current reports is in-place and intermittent (partial) encryption, including of hypervisor datastores. That reaches RADOS as overwrites, not deletes, so the retention you have built today does not cover it on RBD, and only partly covers it on CephFS and RGW.

**About this report.** Your message said a threat model was attached, but no file came with it. I found "ReplicaVault-proposal-v4.md" in your Google Drive and treated its §3 (Threat model and scope), together with your description of what is built, as "your current threat model". Its attacker table lists orchestrator access (cephadm SSH keys, Rook/Kubernetes control) as out of scope, root on OSD hosts as out of scope, and overwrites as a stretch goal.

**Source-reading caveat.** I could not fetch `github.com/ceph/ceph` at tag v19.2.3. Both my fetches and a dedicated sub-agent were blocked by tool URL restrictions or rate limits. So this report contains **no file:line citations from the v19.2.3 tree**. Every Ceph-behavior claim says where it comes from: a Ceph documentation page (usually the "latest" or "squid" page, which I read), a Ceph developer's mailing-list or tracker statement, an upstream PR, or my own inference. A short grep script to close these gaps is at the end of Q3/Q4.

## TL;DR

- **Admin credentials reach root in default cephadm.** The documented SSH key in the config-key store, plus custom-container and extra-container-argument specs, mean client.admin gets root on the hosts unless you (a) remove cephadm's key from the hosts' `authorized_keys` out of band and re-enable it only for maintenance windows, or (b) state an equivalent precondition. Without one of these, the threat model's core claim does not hold.
- **The ransomware that matters most writes in place.** SentinelLabs (Milenkoski & Walter, Sept 8, 2022) documented intermittent encryption in BlackCat, PLAY, Black Basta, Agenda and Qyick. CISA (2024) and SentinelOne document Akira's partial-encryption percentage switch, including on ESXi and, per the updated CISA advisory, Nutanix AHV. Mandiant M-Trends 2026 reports datastore-level encryption. On RBD all of this becomes RADOS overwrites, and on CephFS mostly overwrites. Delete retention covers RBD only for full-object discards, and covers CephFS only the unlink and rename-over patterns. Overwrite retention should move from "stretch" to the top non-goal or the top planned item, stated explicitly.
- **Window sizing and the waiting-out attack.** Backups are targeted in 94% of attacks (Sophos 2024, n=2,974) to 96% (Veeam 2024, n=1,200), and Mandiant says attackers deny recovery before encrypting. Global median dwell time was 14 days in 2025 (M-Trends 2026). A bounded window can always be waited out: destroy step 1, wait W, destroy step 2. The reclaimer must therefore freeze on control-plane events (snapshot-schedule removal, snapshot deletion, flag and config changes, vault-pressure anomalies), not only on delete rates. It must stay fail-closed, which follows SnapLock Compliance and S3 Object Lock Compliance rather than SSD designs that fail open under GC pressure.

## One-page summary: findings that change your threat model

1. **The orchestrator is not a separate credential.** [primary: Ceph docs, cephadm host-management and troubleshooting pages] Cephadm stores its SSH identity in the monitors' config-key store under `mgr/cephadm/ssh_identity_key`. The troubleshooting page shows `ceph config-key get mgr/cephadm/ssh_identity_key > ~/cephadm_private_key` and then `ssh ... root@mon1`. The service-spec documentation (squid) supports `extra_container_args`, `extra_entrypoint_args` and `custom_configs`. The custom container service supports arbitrary `image`, `args`, `bind_mounts` and `entrypoint`. [inferred] Any one of these is a path from client.admin to root. Your §3.1 currently says "Orchestrator access: No" as if it were a separate capability. It must become an **assumption with an enforcement mechanism**.
2. **Your coverage claim must be split by interface.** Delete retention covers CephFS unlink and rename-over, after the MDS purge queue deletes the objects. It covers RBD only when the guest discards whole objects. It covers RGW only for tail objects released to GC, not the head. Guest-filesystem RBD with discard off produces **no RADOS deletes at all** for "write new + delete original" ransomware. [inferred from Ceph docs and developer statements; see Q2]
3. **Intermittent/partial in-place encryption is mainstream, and no prevalence statistics exist.** [primary: SentinelLabs 2022; CISA AA24-109A; SentinelOne ESXi analysis] I found no study that measures what share of attacks use each file-handling pattern. Say so in the paper rather than implying deletion-driven ransomware dominates.
4. **Recovery denial comes before encryption.** [primary: M-Trends 2026 executive edition] Mandiant writes that attackers "conduct reconnaissance to map storage locations… before systematically deleting backup objects", and that they unlink virtualization from backup platforms. This supports your deletion framing for **backup/storage wiping**. It does not support it for the encryption step itself.
5. **The window must exceed detection delay, and detection delay is short for ransomware but stretchable.** Global median dwell time was 14 days in 2025 and 11 days in 2024 (Mandiant). Sophos IR ransomware cases had a median dwell time of 4 days in 2024. RSSD's "timing attack" shows that slowing down deliberately defeats rate-based detection. [primary]
6. **Capacity exhaustion has a precedent, and fail-open loses.** RSSD's GC attack fills a 1 TB SSD at 2.2 GB/s in 7.8 minutes and forces retained data out. FlashGuard and TimeSSD were shown vulnerable to it. [primary: RSSD ASPLOS'22] Your fail-closed default follows the right precedent: SnapLock Compliance, S3 Object Lock Compliance.
7. **Snapshot plans have a generic "wait it out" attack.** Remove the schedules, delete the snapshots (retained for W), wait W, then encrypt. This works against any bounded window unless control-plane changes trigger a freeze. [inferred]
8. **Compliance and erasure (GDPR Art. 17) is unresolved in this pass.** I did not retrieve primary sources. The standard answers (Art. 17(3) exemptions, crypto-shredding) are listed under "claims I could not verify".

## Table for Question 2: file-level pattern × interface → RADOS operations → covered by delete retention

Legend: **Yes** = the destroyed original reaches RADOS as an object delete (or PG removal) that ReplicaVault vaults. **Partial** = some bytes are covered. **No** = destroyed by overwrite, truncate or zero, which is not built. All rows are **[inferred]** from the Ceph docs and developer statements cited in Q2, not from reading the v19.2.3 source.

| File-level pattern | CephFS | RBD + guest FS, discard **off** | RBD + guest FS, discard **on** | RGW (S3) |
|---|---|---|---|---|
| **Overwrite in place (full file)** | OSD writes to the file's existing data objects (write/writefull ranges) → overwrite. **No** | Block writes to the same LBAs → overwrites of existing RBD data objects. **No** | Same as discard off (no free happens). **No** | Not applicable: S3 has no in-place write. Equivalent is PUT over key (row below) |
| **Intermittent / partial encryption in place** | Overwrites of a subset of ranges/objects. **No** | Overwrites of subset of RBD objects. **No** | Same. **No** | Not applicable (whole-object PUT) |
| **Write new file + delete original** | New inode → new objects. Original unlink → stray dir → purge queue → **RADOS deletes** of all original objects (unless hard links, open handles, or CephFS snapshots hold it). **Yes** (Partial if snapshots: data is then destroyed later by snap trim, not built) | New file → writes into free blocks (overwrite or create of RBD objects). Unlink → guest FS metadata overwrites only; **original blocks stay untouched until reused**, then destroyed by overwrite. **No** (bytes survive by accident until reuse) | Unlink → guest issues discard. librbd: a **full-object** discard → object **delete** (or truncate to 0 when snapshots/parent require it); a **partial** discard → **zero/punch-hole or truncate**, or **nothing** if below `discard_granularity_bytes`. **Partial** | DELETE on old key → head delete + tails to GC → GC issues **RADOS deletes** after `rgw_gc_obj_min_wait` (default 7,200 s). **Yes** (versioning off). Versioning on → delete marker only; nothing destroyed until a versioned DELETE, which is **Yes** |
| **Write temp + rename over original** | rename unlinks the target inode → stray → purge → **deletes**. **Yes** (Partial with snapshots) | Same as write-new + delete. **No** | Same as write-new + delete. **Partial** | No server-side rename. Copy + DELETE → **Yes**; PUT over key → next row |
| **PUT over an existing key** (RGW only) | n/a | n/a | n/a | Versioning off: the new head **replaces/overwrites** the old head object, and the old tail chain goes to GC → **deletes**. Head-resident data (first chunk, `rgw_max_chunk_size`, typically 4 MiB) is **overwritten**. **Partial** (small objects: **No**). Versioning on: new instance object, old version untouched → **not destroyed** |
| **Truncate (O_TRUNC then rewrite)** | MDS/client truncate → objects past new EOF **removed**, boundary object **truncated** → **Partial** | Guest-level only; becomes overwrites/frees as above. **No** | Frees → discards as above. **Partial** | n/a |
| **Multipart upload over key** | n/a | n/a | n/a | Parts written as separate `__multipart_` objects. Complete → new manifest/head; old object's tails → GC **deletes**. Aborted uploads → part **deletes**. **Partial** (old head overwritten) |
| **Hypervisor/datastore-level encryption** (ESXi lockers on RBD/iSCSI/NVMe-oF-backed datastores) | n/a | In-place (often partial) writes to VMDK/flat files on the datastore → RBD overwrites. **No** | Same. **No** | n/a |

**What the table means.** Delete retention protects against **wipers** (pool, image, bucket and backup deletion) and against **copy-then-delete** encryptors on CephFS and RGW. It does **not** protect VM disks, which are the most common Ceph block-storage use, against any encryptor, unless the guest uses discard and the encryptor's frees line up with whole 4 MiB objects.

---

## Question 1. How ransomware handles files

### Findings

**1a. Taxonomy and families**

- **Academic taxonomy.**
  - [primary] Kharraz et al. (DIMVA 2015) observed that file-encrypting samples on NTFS used `IRP_MJ_SET_INFORMATION` "to delete the original file after the file is closed and also to overwrite the original file with the encrypted file". Gpcode used "a simple delete operation", and CryptoLocker produced similar traces. Their headline finding: most samples used "only superficial techniques", and the number of families with sophisticated destructive capability "remains quite small".
  - [secondary: SSD-Insider paper describing FlashGuard's classes] FlashGuard (CCS 2017) classifies ransomware by how it writes encrypted files: in-place overwriting (Class A), out-of-place overwriting (Class B, write new + delete), and deleting (Class C).
  - [primary] RSSD (ASPLOS 2022) describes the same split: ransomware "can either use the encrypted data to overwrite the original data, or write the encrypted data to new files while deleting the original copies". Existing detectors key on "read-encrypt-overwrite or read-encrypt-delete" patterns.
- **Intermittent encryption.** [primary: Aleksandar Milenkoski & Jim Walter, SentinelLabs, "Ransomware Developers Turn to Intermittent Encryption to Evade Detection", Sept 8, 2022, which notes the technique shows "a significantly lower intensity of file IO operations and much higher similarity between non-encrypted and encrypted versions"]
  - SentinelLabs reviewed Qyick, Agenda, BlackCat (ALPHV), PLAY and Black Basta, and traced the trend to LockFile in mid-2021.
  - BlackCat offers operator-selectable modes, "the majority of which implement intermittent encryption".
  - PLAY encrypts 0x100000-byte (1 MiB) chunks depending on file size.
  - Black Basta's intermittent scheme is size-based. [secondary: TechRepublic summarizing SentinelLabs] For files under 4 KB, Black Basta encrypts 64 bytes and skips 192.
  - Conflict: cybersecurity-help.cz says "Lockbit was the first ransomware operation who utilized intermittent encryption (in mid-2021)". Deep Instinct contradicts this ("LockBit 2.0 did not use the unique intermittent encryption we saw in LockFile"), and SentinelLabs writes that LockFile was "one of the first major ransomware families to use intermittent encryption… encrypting every other 16 bytes of a file". I follow SentinelLabs.
- **Akira and ESXi lockers.**
  - [primary: CISA AA24-109A] Akira uses ChaCha20 plus RSA and supports "full or partial" encryption, with `-n --encryption_percent` on the Akira_v2 ESXi encryptor. The updated advisory also reports Akira encrypting Nutanix AHV VM disk files, "the first observed instance… beyond the historical targeting of VMware ESXi and Hyper-V"; Halcyon dates this to June 2025.
  - [primary: SentinelOne, "From Conti to Akira"] "Traditionally, Akira ransomware payloads are borrowed from Conti", and `-n`/`--encryption_percent` "sets percentage of file to be encrypted". MONTI's `--size` toggles 10–50% partial encryption.
  - [secondary: Halcyon RRC, "Akira Ransomware Attacks in Under an Hour"] "In one analysis, each of the large files was 10% encrypted using intermittent encryption" (e.g. `HDD01.vmdk`), and Halcyon adds that "Akira is known to set encryption to as low as 1% of a file".
- **Datastore encryption.** [primary: M-Trends 2026] "Modern ransomware campaigns are moving down the stack, encrypting hypervisor datastores rather than individual machines." REDBIKE (Akira) was the second most frequently observed malware family in Mandiant's 2025 investigations.
- **Conti, LockBit (Windows) per-file I/O pattern.** I did not retrieve a primary source that documents whether these encryptors write in place or write a new file. [inferred] Partial/intermittent encryption only makes sense as an in-place write: copying the unencrypted chunks into a new file would forfeit the speed advantage. Every family above that supports intermittent mode therefore most likely overwrites in place.
- **Prevalence data.** **I found none.** No vendor or academic source in this pass reports what share of attacks use each pattern. Do not state or imply a distribution.

**1b. Backups and ordering**

- [primary: Sophos "impact of compromised backups", 2024] The survey covered 2,974 IT/security professionals whose organizations were hit by ransomware in the prior year. 94% said attackers tried to compromise backups, and 57% of those attempts succeeded. Organizations with compromised backups had median recovery costs of $3M, against $375K when backups were not impacted.
- [primary: Veeam Ransomware Trends 2024] The survey covered 1,200 respondents (CISOs, security professionals, backup admins) at organizations hit at least once in 2023. Backup repositories were targeted in 96% of attacks and affected in 76% of cases. On average, 37% of backup repositories were affected. Conflict: Vanson Bourne's case-study page lists 1,400 interviews. Veeam's own report says 1,200.
- [primary: Sophos State of Ransomware 2025] 3,400 respondents from organizations with 100–5,000 employees in 17 countries, surveyed January–March 2025. 50% of attacks resulted in encryption. Only 54% of victims restored data from backups, the lowest in six years.
- **Ordering.** [primary: M-Trends 2026] "Ransomware operators have shifted their primary objective… to recovery denial", with attackers "systematically deleting backup objects from cloud storage and local systems", unlinking virtualization from backup platforms, or "encrypting local recovery points". This is backup destruction **before or alongside** encryption.
- [secondary: Halcyon vendor blog] Attackers "manipulate retention settings to trigger automatic purge", and some "abuse time synchronization to release immutable retention locks". Treat this as an unverified vendor claim, but it is directly relevant to the reclaimer's clock (Q3b).
- **Timelines.** [primary: M-Trends 2026] The median time from initial access to hand-off to a secondary group fell from more than 8 hours (2022) to 22 seconds (2025). [primary: Sophos Active Adversary 2025, 2024 cases] The median time to the first attempt on Active Directory was 11 hours, and the median from attack start to exfiltration was 72.98 hours. [secondary: Help Net Security on Sophos AAR 2026] 661 cases between November 1, 2024 and October 31, 2025, with a median time to Active Directory of 3.4 hours. 88% of ransomware encryption was deployed outside business hours. **I found no published median for "intrusion → backup deletion" as a separate interval.**

**1c. Detection delay** (each with year and sample definition)

| Source | Data year | Sample | Figure |
|---|---|---|---|
| Mandiant M-Trends 2026 [primary] | Jan 1–Dec 31, 2025 | Mandiant Consulting investigations of targeted attack activity (>500k IR hours) | Global median dwell 14 days (11 in 2024). Espionage and DPRK IT-worker cases 122 days. In ransomware cases the adversary notified the victim 44% of the time |
| Mandiant M-Trends 2025 [primary] | 2024 | Same definition | Global median 11 days. 5 days when the adversary notified ("notably in ransomware cases"), 10 days when detected internally, 26 days when notified externally |
| Sophos Active Adversary 2025 [primary] | 2024 | Selected Sophos IR + MDR cases (>400) | Median dwell 2 days overall. IR: 7 days overall, 4 days for ransomware. MDR: 3 days for ransomware |
| Sophos Active Adversary 2026 [secondary] | Nov 2024–Oct 2025 | 661 IR + MDR cases, 70 countries | Median dwell 3 days |
| RSSD [primary, citing a third party] | n/a | n/a | Attackers "hide in the victim's network for an average of 11 days before deploying their ransomware" |

[inferred] Ransomware dwell is short because the attacker announces itself. The figure that matters for ReplicaVault is the time **from the first destructive storage action to detection**. No source measures that interval directly.

### Recommendations (Q1)

- Reframe §2.4 as **"wipers and recovery-denial first; encryptors only where they delete"**. Cite M-Trends 2026 for recovery denial. Cite SentinelLabs, CISA and SentinelOne for in-place/intermittent encryption as the reason overwrites cannot be ignored.
- State explicitly that no prevalence data exists for the file-handling patterns. Use the FlashGuard/RSSD taxonomy as the framework.
- Size default windows against **adversary patience**, not median dwell. Report coverage as a function of window length (your Figure B), with 4-day (Sophos IR ransomware) and 14-day (Mandiant global) markers.

---

## Question 2. How each pattern reaches RADOS

### Findings

**2a. CephFS**
- [secondary-primary: Greg Farnum (Ceph developer), ceph-users, June 2022] "Once files are unlinked they get moved into the stray directory, and then into the purge queue when they are truly unused. The purge queue processes them and deletes the backing objects… turn off the MDS, as that is what performs the actual deletions."
- [secondary: John Spray, ceph-users] Purge starts "within a couple of journal-latencies of the unlink" if nothing holds the file open.
- [secondary: ceph-users] Hard links keep strays alive, because CephFS data objects are named by inode number.
- [primary: Ceph tracker #11950] The persistent purge queue (one Journaler per MDS) was introduced for Luminous.
- [primary: ceph/ceph PR #72131, a recent main-branch change, not in v19.2.3] StrayManager journals stray removal after PurgeQueue deletes the objects.
- [inferred] Overwrites go straight from client to OSD as writes. Truncate goes through the client/MDS and removes objects past EOF. Rename-over unlinks the target inode, which then follows the stray → purge path.

**2b. RBD with a guest FS**
- [primary: Ceph tracker #38146, fixed in v14.1.0] `rbd_skip_partial_discard` was replaced by a minimum aligned-discard threshold, `rbd_discard_granularity_bytes`, then defaulting to 64 KiB. "Any aligned discard extents smaller than this threshold should be skipped."
- [primary: PR #50158/#50159] Setting `rbd_skip_partial_discard = false` "will set `rbd_discard_granularity_bytes = 0` internally". Misaligned discards are rounded inside `ImageRequest.cc`.
- [primary: Jason Dillaman, tracker #18352] "If you discard a full backing object (defaults to 4MB), zeroes won't be written and the backing object will be deleted / unreferenced at the HEAD revision of the object."
- [inferred] A partial discard becomes a zero (punch-hole) or a truncate when it reaches the object end. With snapshots present, a full-object discard leaves the data in the snapshot clone, so that data is destroyed later by snap trim.

**2c. RGW**
- [primary: Ceph docs, RGW config reference] RGW "purges the storage space used for deleted and overwritten objects… some time after the gateway deletes the objects from the bucket index". `rgw_gc_obj_min_wait` is "the minimum time… that RGW waits before purging a deleted object's data".
- [primary: ceph.io blog, 2025] RGW uses a head/tail layout. Deletes and overwrites send orphaned tail RADOS objects to the GC queue.
- [primary: Eric Ivancich (RGW lead), ceph-users, Nov 2020] The default `rgw_gc_obj_min_wait` is 2 hours. If the GC queue "ever becomes full then tail segments will be deleted in-line with object removal operations". The same email documents an Octopus 15.2.0–15.2.6 bug in which GC deleted the tails of objects still being read.
- [inferred] The deletion path is GC issuing RADOS deletes, inline or delayed, so it is still covered by delete retention. The head object is overwritten on PUT-over-key, so it is not covered.

### Recommendations (Q2)

- Put the table in the paper. Claim coverage **per interface** rather than "destructive operations issued through Ceph's command surface".
- For RBD, evaluate guest workloads with discard on and off. Measure how often frees land as full-object discards: ext4 or XFS with `discard`, and periodic `fstrim`.
- Treat the RGW head and the CephFS boundary-object truncate as overwrite cases, belonging with the overwrite work.

---

## Question 3. What Ceph admin credentials reach beyond the data path

### Findings

**3a. Host access**
- **Cephadm SSH key.** [primary: docs.ceph.com "latest" host-management and troubleshooting pages; the same text appears in the quincy and octopus docs] Cephadm stores its SSH key in the monitor config-key store under `mgr/cephadm/ssh_identity_key` and `ssh_identity_pub`. The troubleshooting page retrieves the private key with `ceph config-key get` and then SSHes as root. The octopus docs say cephadm must log in as a user that can "download container images, start containers and execute commands without prompting for a password", with root as the default.
  - [secondary: osism/testbed PR #2958] Notes that `ceph config-key get mgr/cephadm/ssh_identity_key` "hands it back to anyone with Ceph admin".
- **Container specs.** [primary: docs.ceph.com/en/squid/cephadm/services] The ServiceSpec signature includes `extra_container_args`, `extra_entrypoint_args` and `custom_configs`. [primary: docs.ceph.com latest, custom container service] Specs accept `image`, `entrypoint`, `args` (for example `--net=host`) and `bind_mounts` of host paths.
- [inferred] A spec with a privileged container or a bind mount of `/`, or `ceph orch upgrade start --image <attacker image>`, is root on the hosts. So is `ceph orch device zap` for destroying devices, which your proposal already notes. I did not read `src/pybind/mgr/cephadm/` at v19.2.3 to confirm whether any argument filtering exists.
- **Rook.** I found no sources in this pass. [inferred] The Ceph admin keyring in Rook does not by itself carry Kubernetes API credentials, but the operator and toolbox pods run with Kubernetes privileges. This is unverified.

**3b. Weakening retention without root**
- [primary: Ceph squid pools docs, via sub-agent] Pool deletion requires `mon_allow_pool_delete=true`, which an admin can set, plus `--yes-i-really-really-mean-it`.
- [secondary + inferred, via sub-agent] Pool size 1 requires `mon_allow_pool_size_one=true` plus `--yes-i-really-mean-it`. The error string "configuring pool size as 1 is disabled by default" is confirmed by a user report. The code location in `OSDMonitor.cc` was not read.
- [inferred] Both guards are admin-settable, so they are not defenses. These need **no** host access: `ceph tell osd.* config set` / `injectargs`, `ceph osd destroy` (it removes cephx keys and marks the OSD destroyed but does not zap the device), `ceph osd purge`, `ceph osd lost`, mgr module enable/disable, and dashboard API calls.
- [inferred] These **do** need host access: the admin socket (`ceph daemon`), `ceph-objectstore-tool`, `ceph-bluestore-tool`, raw devices, and host time and NTP. One exception: an orchestrator path (3a) makes all of these reachable.
- [inferred] `ceph tell osd.N compact` compacts RocksDB but does not free pinned extents. I could not verify this.
- [inferred] Your design already ignores retention settings from the central config database. The remaining risk is **debug and injection options** that change BlueStore allocation or fsck/repair behavior, for example options that trigger repair at mount. Your §4.3 inventory should enumerate them.

**3c. Destroying data without deleting it** (all reachable via librados with admin caps) [inferred]
- `writefull`, `write` at an offset, `truncate`, `zero`: overwrites, not covered.
- `omap-clear` / `rmomapkey`, `rmxattr`: destroys RGW bucket indexes, CephFS directory omap, and RBD header metadata. The data stays, but the namespace is lost. Not covered.
- Copy-and-delete tricks (`rados cppool` is deprecated; I did not verify its v19 status) end in deletes, which are covered.
- Pool size 1 followed by OSD failure or `osd lost` and `mark_unfound_lost delete`: covered (your correctness study's primary-retains fix, plus the built `mark_unfound_lost` path).
- Snapshot removal followed by trim: not built.

**3d. Hardening to make "Ceph admin ≠ host root" true** — see the recommendations below.

### Recommendations (Q3)

1. **Primary control: revoke cephadm's SSH access from the hosts out of band.** After deployment, remove cephadm's public key from root's `authorized_keys` on every host, as root through your out-of-band channel. Re-add it only for maintenance windows. Then the key in config-key is useless, and so are specs and `orch upgrade`.
   - Cost: no automated daemon redeploy, upgrade, OSD replacement, or failed-host recovery outside windows. Health-driven reconciliation stops. `ceph orch` reports hosts offline.
   - Optionally use a non-root SSH user with a restricted sudoers file. I did not verify whether cephadm works with restricted sudo. It needs container runtime access, which is effectively root.
2. **Do not hand out client.admin.** Create day-to-day keys with `profile`-based caps that exclude `config-key` reads and `mgr` orchestrator commands. Your adversary still holds client.admin, so this narrows only the realistic, non-worst case.
3. **Clock.** The reclaimer must use host time under root's control: chrony config owned by root, with alarms on time jumps. Treat time as a TCB item, since some vendors report attackers abusing time sync against immutability (unverified).
4. **Rook.** State it as out of scope, or require that Ceph credentials and Kubernetes RBAC are issued to disjoint principals.
5. **Close the source gap before submission.** Clone tag v19.2.3 and grep `src/pybind/mgr/cephadm/` for `ssh_identity_key`, `extra_container_args` and `bind_mounts`, and `src/mon/OSDMonitor.cc` for `mon_allow_pool_size_one`, `mon_allow_pool_delete` and `"lost"`. The sub-agent's suggested commands: `git clone --depth 1 --branch v19.2.3 https://github.com/ceph/ceph`, then `grep -n` for those strings.

---

## Question 4. Overwrite protection options

### Findings

**4a. Rolling snapshots plus snap-trim retention**
- [inferred] The recovery point equals the snapshot interval. Bytes written and then overwritten between snapshots are lost.
- [inferred] The defeat is: remove the snapshot schedules (`rbd`/CephFS snap-schedule commands, all admin-reachable), delete the existing snapshots, wait out W, then encrypt. With snap-trim retention built, deleting snapshots alone gains the attacker nothing, but **waiting out W still works**.
- [primary: RSSD] RSSD's timing attack is the published analogue: slow down and blend with normal I/O until retained data ages out.

**4b. BlueStore overwrite mechanics**
- [primary: Ceph squid BlueStore Configuration Reference] "In Mimic and earlier releases, the default values were 64KB for rotational media (HDD) and 16KB for non-rotational media (SSD)"; Octopus changed SSD to 4KB and Pacific changed HDD to 4KB. "Writes smaller than min_alloc_size must first pass through the BlueStore journal" before an overwrite. Existing OSDs keep the value they were created with.
- [primary: Igor Fedotov (BlueStore developer), ceph-devel, Feb 2019] Big writes, aligned to `min_alloc_size`, "always trigger allocation of the new blob and writing to a different location". Small overwrites of existing data go through the deferred procedure, which "performs disk block overwrite at exactly the same location".
- [primary: PR #33434, 2020, via sub-agent] Added `BigDeferredWriteContext::can_defer`, so `_do_write_big` can also overwrite in place through the deferred path when the blob-aligned length is below `prefer_deferred_size`. The same PR raised `bluestore_prefer_deferred_size_hdd` to 64K. Later commits (99e3fe6, bbb08c4) made the comparison non-inclusive. Whether these are exactly as described at v19.2.3 is unverified.
- [inferred, not read at v19.2.3] Released physical extents are collected in `_wctx_finish` (via `old_extents` → `put_ref` → `txc->released`) and returned to the allocator after the KV commit.
- [inferred] Defaults are likely `bluestore_prefer_deferred_size_ssd = 0` and `_hdd = 64 KiB`. That gives two regimes:
  - **SSD**: aligned overwrites allocate new space and release old extents, so you could pin them at release with your existing mechanism. Sub-4 KiB unaligned writes are read-modify-write in place.
  - **HDD**: overwrites under 64 KiB go in place through the WAL, so the old bytes are gone with no release to intercept. Retention there needs a copy.
- **Cost of "first overwrite per object per window".** **I found no measured figure.** [inferred]
  - Space: about the unique bytes overwritten per window.
  - I/O: about zero extra on the SSD release-pinning path. On HDD deferred paths, a read plus a copy of the overwritten range (at least 4 KiB, up to 64 KiB) on first touch.
  - Metadata: a vault onode, or a per-object "epoch" marker, per object per window.
  - Alternative: an OSD-local clone into the vault on first write, using BlueStore's refcounted shared-blob clone, which is the same COW machinery as RADOS snapshots. Your move currently refuses shared blobs, so this needs cross-collection clone support.

**4c. Prior systems**
- [primary] RSSD retains all stale pages, offloads them to a remote server, and remaps trimmed addresses to retain trimmed data. RSSD's Table 1 rates FlashGuard and TimeSSD as defending the GC attack but not the timing or trimming attacks, with partial recovery.
- [primary: FlashGuard slides] FlashGuard "only retains invalid pages that have been read", i.e. pages read and then invalidated, matching the read-encrypt-overwrite pattern.
- [primary: AWS docs] S3 Object Lock needs versioning. Overwrites create new versions, so retention is per-version.
- [primary: NetApp docs] SnapLock commits files to WORM. Once committed, a file "cannot be modified, even after the retention period has expired".
- [from your proposal; not re-verified here] S4 kept every version for a detection window.
- [not verified in this pass] ZFS and NetApp snapshots.

### Recommendations (Q4)

- Make **"first overwrite per object per retention epoch"** the planned design. Use **release-pinning** where BlueStore allocates new space (SSD-class, aligned) and **copy-on-first-touch** on the deferred path. Report the copy share like you report the copy-fallback share.
- Until it is built, list overwrite as a **non-goal with a stated consequence**: no protection for RBD-backed VMs against encryptors. Do not leave it as a "stretch" in the scope section.
- Make the reclaimer freeze on **snapshot-schedule removal and snapshot deletion**, and recommend W ≥ the deployment's realistic detection delay. Present the waiting-out attack yourself, before reviewers do.

---

## Question 5. Threat-model conventions in comparable papers

### Findings

- [primary] **RSSD (ASPLOS'22).**
  - Adversary: malicious users who "elevate their privilege to run as administrators and disable/destroy the software-based data backup solutions".
  - TCB: "We do not assume the OS is trusted, instead, we trust the SSD firmware", on grounds of hardware isolation and smaller TCB.
  - Out of scope: board-level physical attacks, side-channel and bus-snooping attacks.
  - Recovery runs in an isolated environment, and only the owner can access the remote store.
- [primary, via RSSD] **FlashGuard, TimeSSD.** Both assume "ransomware rarely considers SSD properties". RSSD criticized exactly this, with the GC, timing and trimming attacks. That is the clearest published "later paper criticizes scope" example.
- [secondary: FlashGuard slides] FlashGuard's threat model: "Ransomware with kernel privilege can destroy data backups"; the goal is defense against encryption ransomware.
- [from your proposal] **S4.** Client operating systems untrusted, the storage server trusted.
- I did not retrieve reviewer comments for any paper. Later work that positions against these (for example SrFTL in ACM TOS, and VaultFS on arXiv 2024) appeared in search results, but I did not read their critiques.

### Recommendations (Q5)

- Use RSSD's structure: adversary privilege, TCB with justification, explicit physical and side-channel exclusions, and isolated recovery.
- Your TCB adds the **host OS and root account**, which RSSD does not trust. Justify this the way RSSD justifies firmware: privilege separation from the Ceph control plane, enforced by the Q3 hardening.
- Pre-empt the RSSD-style critique by **evaluating GC-style (vault exhaustion), timing (slow destruction) and trim-style (discard) attacks** against ReplicaVault yourself.

---

## Question 6. Resource exhaustion: fail-closed vs fail-open

### Findings

- [primary: RSSD] The **GC attack**: with a 1 TB SSD at 2.2 GB/s, "the SSD will be full in 7.8 minutes", forcing release of retained data. That is device-level fail-open.
  - Measured retention: stale data lasted 0.9–11.2 days at 50% capacity used, and 0.12–7.4 days at 80%, across enterprise traces.
  - RSSD's bound is to **extend capacity remotely** (NVMe-oE offload) rather than refuse writes.
- [primary: NetApp, AWS docs] SnapLock Compliance and S3 Object Lock Compliance do not allow early deletion by anyone. AWS adds "including the root user". So retained data **cannot** be freed under pressure: fail-closed.
  - Governance mode (S3) and Enterprise mode with audited privileged delete (SnapLock) are the escape hatches.
  - The SnapLock audit log volume has a minimum retention of 6 months, and privileged delete is disabled by default.
- [primary: Ivancich] Ceph's own RGW GC **fails open to inline deletion** when its queue fills. This is still a delete, so still vaulted, but it shows Ceph's defaults prefer reclaiming.
- I did not find documentation of SnapLock "volume full" behavior or of TimeSSD's exact behavior at capacity.

### Recommendations (Q6)

- Keep **fail-closed** as the default. Cite SnapLock and Object Lock Compliance as precedent, and RSSD's GC attack as why fail-open fails.
- **Bound the attacker:**
  - a per-OSD vault budget, counted toward OSD fullness;
  - per-pool and per-client vault quotas, so one tenant cannot exhaust retention for others;
  - an alarm when vault growth rate exceeds a policy threshold, which also triggers freeze.
- Offer "expire-oldest" only as a **governance-mode analogue** that requires an out-of-band root action, not an automatic policy.
- Answer your open question 4 (pool deletion under fail-closed) explicitly: reject the whole command, or retire all PGs. A partial pool deletion should never be possible.

---

## Question 7. GDPR right to erasure vs mandatory retention

### Findings

- I did not retrieve primary sources on this in this pass. The AWS Object Lock page I read describes Compliance mode as protecting data "for regulatory compliance" and says objects cannot be deleted by any user. It does not discuss GDPR.

### Recommendations (Q7, all [inferred], to verify)

- State in non-goals that ReplicaVault delays physical erasure by at most W plus the reclaimer interval.
- Recommend crypto-shredding: per-tenant or per-subject keys, for example RGW SSE or client-side encryption, so that erasure is effective immediately even while ciphertext sits in the vault.
- Keep W short and documented, and expose an **audited, out-of-band, root-only early-release** path (SnapLock Enterprise "privileged delete" analogue) for legal erasure orders.
- Verify the GDPR Article 17(3) exemptions and vendor statements before citing them.

---

## Proposed revision of the threat model

### Adversaries

| ID | Adversary | Capabilities | Status |
|---|---|---|---|
| A1 | **Ceph-credential holder** (stolen client.admin, automation or agent key) | Any librados, mon, mgr or `ceph tell` command; placement manipulation; config/flag changes; patience (can wait) | **Primary adversary** |
| A2 | **Tenant-level ransomware** inside a CephFS client, RGW user or RBD guest | File/object writes, deletes, discards via its own interface | In scope for deletes; overwrites listed per row below |
| A3 | **Orchestrator holder** (cephadm SSH key usable, Rook/K8s admin) | Root on hosts | Out of scope, **but A1 becomes A3 unless assumption S1 holds** |
| A4 | **Operator error / misbehaving agent** | Same as A1, non-adaptive | In scope (subsumed by A1) |
| A5 | Host root, physical, firmware, OSD binary modification | — | Out of scope |

### Trusted computing base
OSD binary; host OS and root; host clock (chrony under root); root-owned retention policy file; reclaimer daemon and its Unix account; retention ledger.

### Assumptions
- **S1 (orchestrator separation, enforced).** Cephadm's public key is absent from hosts' `authorized_keys` outside maintenance windows, or an equivalent control is in place. Without S1, every guarantee is void.
- **S2.** The defender has an out-of-band root channel and an alert path that does not run through Ceph.
- **S3.** Replicated pools only, with size ≥ 1; the primary always vaults.
- **S4.** Detection, by any means, occurs within W of the first destructive action, or a freeze trigger fires first.
- **S5.** Retention options are read only from the local policy file. No Ceph command shortens retention.

### Goals
- **G1.** No data destroyed by an object delete, a PG-level removal (pool deletion, size reduction, stray removal) or `mark_unfound_lost delete` is irreversibly lost within W, under any single OSD failure.
- **G2.** A1 cannot shorten W or release vault entries.
- **G3.** Vault exhaustion causes rejection of destructive operations (fail-closed), never silent release.
- **G4 (planned).** The pre-overwrite state of each object is retained once per epoch.

### Non-goals
- Ransomware detection.
- Erasure-coded pools.
- Protection against A3 or A5.
- Corruption that stays undetected for longer than W.
- Immediate GDPR physical erasure: W bounds the delay.
- Namespace/metadata destruction via omap/xattr overwrite, until overwrite retention covers omap.

### Attacks and defenses

| # | Attack | Defense | Status |
|---|---|---|---|
| 1 | `rados rm` / purge of objects | Two-OSD zero-copy vault | **Covered** |
| 2 | Pool deletion | Retired PG collections on every holder | **Covered** |
| 3 | Size reduction; stray-PG removal | PG-level retention | **Covered** |
| 4 | Size 1 + OSD lost + `mark_unfound_lost delete` | Primary vaults; lost-delete path retained | **Covered** |
| 5 | Placement manipulation (primary-temp, upmap, out) during deletes | Primary + replica retention, recomputed per delete | **Covered** (tested) |
| 6 | CephFS write-new+unlink / rename-over encryptors | Purge-queue deletes vaulted | **Covered** (snapshot-held data: planned) |
| 7 | RBD guest encryptor, discard on, full-object frees | Deletes vaulted | **Covered** |
| 8 | RBD guest encryptor, partial discards / discard off | Overwrite / zero retention | **Planned** |
| 9 | In-place or intermittent encryption (CephFS, RBD, ESXi datastores on RBD) | First-overwrite-per-epoch retention | **Planned** |
| 10 | RGW PUT-over-key | Tails covered via GC deletes; head needs overwrite retention | **Covered (tails) / Planned (head)** |
| 11 | truncate / zero / writefull via librados | Overwrite retention | **Planned** |
| 12 | omap clear / rmxattr (bucket index, dir omap, RBD header) | Overwrite retention extended to omap/xattrs | **Open** |
| 13 | Snapshot deletion followed by trim | Snap-trim retention | **Planned** |
| 14 | Remove snapshot schedules, wait W, then encrypt | Freeze on control-plane events; W ≥ detection delay | **Open** |
| 15 | Slow destruction below rate thresholds (timing attack) | Control-plane triggers; per-pool vault-growth alarms | **Open** |
| 16 | Vault exhaustion (write/delete churn) | Per-OSD budget, fail-closed, per-pool quotas | **Planned** |
| 17 | `ceph config set` / `injectargs` / debug options affecting BlueStore or the vault | Policy ignores central config; audited inventory of debug options | **Planned** (inventory) |
| 18 | Meta-collection commands reaching the vault namespace | Namespace guard | **Planned** |
| 19 | Read cephadm SSH key / spec with privileged container or bind mounts / `orch upgrade` to a malicious image / `orch device zap` | Assumption S1 (remove key from hosts) | **Out of scope if S1 holds; otherwise breaks all guarantees** |
| 20 | Rook/Kubernetes control | Disjoint principals | **Out of scope** |
| 21 | Clock manipulation to expire retention | Host-root-owned time source; reclaimer alarms on jumps | **Planned** |
| 22 | Root on host, raw device access, ceph-objectstore-tool / ceph-bluestore-tool | — | **Out of scope** |
| 23 | Erasure-coded pool deletion | — | **Out of scope** |

---

## Claims I could not verify

- Every Ceph source location at tag v19.2.3: `_do_write_small`, `_do_write_big`, `_wctx_finish`, `BigDeferredWriteContext`, the option defaults in `global.yaml.in`, `OSDMonitor.cc` checks for pool size 1, pool delete and `osd lost`, cephadm handling of `ssh_identity_key` and specs, librbd discard paths, `PurgeQueue.cc`/`StrayManager.cc`, and RGW GC/multipart code. **No file:line citations are given.** All are inferred from docs, developer statements and PRs.
- Default `bluestore_prefer_deferred_size_ssd = 0` and `_hdd = 64 KiB` at v19.2.3.
- Whether any cephadm code filters `extra_container_args`, `bind_mounts` or custom images. Whether cephadm works with a restricted sudo user.
- Rook: whether Ceph admin credentials give any Kubernetes or host access.
- Whether `ceph osd destroy` / `purge`, `ceph tell ... compact`, or any OSD debug option can free BlueStore space.
- `rados cppool` status in v19.
- Per-family file-I/O pattern (in place vs new file vs rename) for LockBit, Conti, Akira (Windows) and Black Basta (beyond intermittent mode). Any prevalence data for the patterns.
- Halcyon's claim that attackers abuse time synchronization to release immutable locks.
- A secondary site's attribution of "96% targeted / 76% compromised" to Sophos State of Ransomware 2026. Those figures match Veeam 2024 and may be misattributed.
- Veeam 2024 sample size: Veeam says 1,200 and Vanson Bourne lists 1,400.
- Any published interval for "intrusion → backup deletion".
- Reviewer criticisms of S4, FlashGuard, TimeSSD or RSSD beyond RSSD's own critique.
- SnapLock behavior when a Compliance volume fills. TimeSSD behavior at capacity.
- All GDPR Article 17 analysis and AWS/NetApp statements on erasure vs WORM.
- S4, ZFS and NetApp snapshot details (taken from your proposal or general knowledge, not re-read).
- Cost of first-overwrite-per-epoch retention: no measured figure exists in the sources I found.