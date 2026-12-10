SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c

REPO := /root/atools-rust
LIBEXEC := /usr/local/libexec/atools
HOST_TARGET := /var/tmp/atools-rust-target
PREFLIGHT_TMP := /var/tmp/atools-rust-preflight

.PHONY: preflight install-libexec measure-pod verify-compliance-staging verify-proofs-rust verify-wave0 check-anticheat

preflight:
	@branch="$$(git -C $(REPO) rev-parse --abbrev-ref HEAD)"; \
	[[ "$$branch" == "wip/rust-migration" ]] || { echo "FAIL: branch=$$branch (expected wip/rust-migration)" >&2; exit 1; }
	@free_gb="$$(df -BG --output=avail / | tail -n 1 | tr -dc '0-9')"; \
	(( free_gb >= 5 )) || { echo "FAIL: free disk $${free_gb}G < 5G stop-gate" >&2; exit 1; }; \
	echo "OK: branch=wip/rust-migration free_disk=$${free_gb}G"
	@[[ ! -e $(REPO)/rust/target && ! -e $(REPO)/rust/vendor ]] || { echo "FAIL: rust/target or rust/vendor exists in repo" >&2; exit 1; }
	@env -u PYTHONPATH PYTHONPATH="$(REPO)/src" REPO="$(REPO)" python3 -c 'import os, pathlib, core.duration; p = str(pathlib.Path(core.duration.__file__).resolve()); repo = os.environ["REPO"]; assert p.startswith(repo + "/src/"), p; print("OK: oracle_realpath=" + p)'
	@mkdir -p "$(PREFLIGHT_TMP)"; \
	TMPDIR="$(PREFLIGHT_TMP)" $(REPO)/rust/bin/pod-cargo metadata --no-deps --format-version 1 >/dev/null; \
	rm -rf "$(PREFLIGHT_TMP)"
	@for f in rules/git-safety.md hooks/pre-commit .cursor/skills/atools-repair/SKILL.md; do \
	  if [[ -f "$(REPO)/$$f" && -f "/root/atools/$$f" ]] && ! cmp -s "$(REPO)/$$f" "/root/atools/$$f"; then \
	    echo "WARN: SYNC drift vs /root/atools on $$f"; \
	  fi; \
	done
	@echo "PREFLIGHT_OK"

install-libexec: preflight
	@rel_tmp="$$(mktemp -d /var/tmp/atools-rel-XXXXXX)"; \
	trap "rm -rf $$rel_tmp" EXIT; \
	flock /tmp/atools-cargo.lock nice -n 10 env TMPDIR="$$rel_tmp" CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 \
	  $(REPO)/rust/bin/pod-cargo build --workspace --bins --release; \
	mkdir -p "$(LIBEXEC)"; \
	for name in asessions abench atools-tmux arouter afleet; do \
	  install -m 0755 "$$rel_tmp/target/release/$$name" "$(LIBEXEC)/$${name}.tmp.$$$$"; \
	  mv -f "$(LIBEXEC)/$${name}.tmp.$$$$" "$(LIBEXEC)/$$name"; \
	done; \
	sha256sum $(LIBEXEC)/{asessions,abench,atools-tmux,arouter,afleet}

measure-pod: preflight
	@mroot="/var/tmp/atools-measure-pod-$$$$"; \
	unit="atools-measure-pod-$$$$"; \
	trap "rm -rf $$mroot /tmp/$$unit.peak" EXIT; \
	mkdir -p "$$mroot/workspace" "$$mroot/tmp"; \
	cp -a "$(REPO)/rust" "$$mroot/workspace/rust"; \
	( \
	  peak=0; \
	  for _ in $$(seq 1 1200); do \
	    if [[ -r "/sys/fs/cgroup/system.slice/$${unit}.service/memory.peak" ]]; then \
	      cur="$$(cat "/sys/fs/cgroup/system.slice/$${unit}.service/memory.peak" 2>/dev/null || echo 0)"; \
	      (( cur > peak )) && peak="$$cur"; \
	      echo "$$peak" > "/tmp/$${unit}.peak"; \
	    fi; \
	    sleep 0.5; \
	  done \
	) & \
	sampler_pid=$$!; \
	t0="$$(date +%s)"; \
	flock /tmp/atools-cargo.lock systemd-run --wait --pipe \
	  --unit="$$unit" \
	  --property=MemoryAccounting=yes \
	  --property=MemoryMax=2G \
	  --property=TasksMax=128 \
	  --property=RuntimeMaxSec=900 \
	  --property=PrivateNetwork=yes \
	  --property=ProtectSystem=strict \
	  --property=ProtectHome=yes \
	  --property=ReadWritePaths="$$mroot/tmp" \
	  --property=WorkingDirectory="$$mroot/workspace" \
	  --setenv="TMPDIR=$$mroot/tmp" \
	  --setenv="CARGO_BUILD_JOBS=1" \
	  --setenv="CARGO_INCREMENTAL=0" \
	  -- /bin/bash -lc 'set -euo pipefail; ./rust/bin/pod-cargo clippy --workspace --all-targets -- -D warnings; ./rust/bin/pod-cargo test --workspace -- --test-threads=2'; \
	elapsed=$$(( $$(date +%s) - t0 )); \
	kill "$$sampler_pid" 2>/dev/null || true; \
	wait "$$sampler_pid" 2>/dev/null || true; \
	peak_bytes="$$(cat "/tmp/$${unit}.peak" 2>/dev/null || echo 0)"; \
	peak_mib=$$(( peak_bytes / 1048576 )); \
	echo "MEASURE_POD_RESULT elapsed_sec=$$elapsed (gate<=540) host_cgroup_memory_peak_mib=$$peak_mib (gate<=1536) bytes=$$peak_bytes"; \
	(( elapsed <= 540 )) || { echo "FAIL: elapsed $$elapsed > 540s" >&2; exit 1; }; \
	(( peak_mib <= 1536 )) || { echo "FAIL: memory.peak $${peak_mib} MiB > 1536 MiB" >&2; exit 1; }

verify-compliance-staging: preflight
	@stg="$$(mktemp -d /tmp/atools-comp-stg-XXXXXX)"; \
	trap "rm -rf $$stg" EXIT; \
	mkdir -p "$$stg/sys_bin" "$$stg/user_bin"; \
	for b in arouter asessions abench afleet; do \
	  ln -sf "$(REPO)/bin/$$b" "$$stg/sys_bin/$$b"; \
	  ln -sf "$(REPO)/bin/$$b" "$$stg/user_bin/$$b"; \
	done; \
	for t in acheap abalanced asmart; do \
	  printf '#!/usr/bin/env bash\nexec "%s/sys_bin/arouter" %s "$$@"\n' "$$stg" "$${t#a}" > "$$stg/sys_bin/$$t"; \
	  chmod 0755 "$$stg/sys_bin/$$t"; \
	done; \
	echo "=== COMPLIANCE STAGING: DEFAULT (PYTHON) ==="; \
	ATOOLS_SYS_BIN="$$stg/sys_bin" ATOOLS_USER_BIN="$$stg/user_bin" PATH="$$stg/user_bin:$$stg/sys_bin:$$PATH" \
	  bash "$(REPO)/audit/atools-compliance_audit.sh" --adapter cursor --repo "$(REPO)"; \
	echo "=== COMPLIANCE STAGING: ATOOLS_RUST_ALL=1 ==="; \
	ATOOLS_RUST_ALL=1 ATOOLS_SYS_BIN="$$stg/sys_bin" ATOOLS_USER_BIN="$$stg/user_bin" PATH="$$stg/user_bin:$$stg/sys_bin:$$PATH" \
	  bash "$(REPO)/audit/atools-compliance_audit.sh" --adapter cursor --repo "$(REPO)"

verify-proofs-rust: preflight
	@for s in engines commit_msg; do \
	  echo "=== PROOF SUITE (RUST): $$s ==="; \
	  (cd "$(REPO)" && ATOOLS_RUST_ALL=1 PYTHONPATH=/nonexistent PATH="$(REPO)/bin:$$PATH" \
	    bash "$(REPO)/proof/run_suite_$${s}.sh"); \
	done
	@echo "=== DETACHED LONG-FLAG SPAWN SMOKE (RUST) ==="
	@lab="w6-make-smoke-$$$$"; \
	ATOOLS_RUST_ALL=1 PYTHONPATH=/nonexistent ATOOLS_NOTIFY_DISABLE=1 ATOOLS_TEST_MODE=1 \
	  "$(REPO)/bin/arouter" --engine goose --model google:gemini-3.8-flash --detach --label "$$lab" --timeout 10s "echo smoke" >/dev/null; \
	"$(REPO)/bin/arouter" kill "$$lab" >/dev/null 2>&1 || true
	@echo "=== ROLLBACK PRECEDENCE SMOKE (ATOOLS_USE_PY=1 overrides ATOOLS_RUST_ALL=1) ==="
	@ATOOLS_USE_PY=1 ATOOLS_RUST_ALL=1 "$(REPO)/bin/arouter" --show >/dev/null
	@echo "VERIFY_PROOFS_RUST_OK"

check-anticheat:
	@git -C $(REPO) diff --quiet -- rust/Cargo.toml rust/Cargo.lock rust/.cargo/config.toml "rust/crates/*/tests/fixtures/**" || { \
	  echo "FAIL: unauthorized edits to protected Cargo/config/fixture files" >&2; exit 1; }
	@echo "ANTICHEAT_OK"

verify-wave0: preflight check-anticheat
	@mkdir -p "$(HOST_TARGET)"
	@TMPDIR="$(HOST_TARGET)" $(REPO)/rust/bin/pod-cargo clippy -p atools-core --all-targets -- -D warnings
	@TMPDIR="$(HOST_TARGET)" $(REPO)/rust/bin/pod-cargo test -p atools-core -- --test-threads=2
