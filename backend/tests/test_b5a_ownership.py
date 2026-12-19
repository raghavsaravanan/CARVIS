# ci-shard: db-8
"""M2 B5a (T-N8-6): B4's ownership tests again at revision 0010, with the workspace-wide read policies restored.

Under the owner-only policies a member's ``UPDATE ... WHERE id = ...`` of another member's row finds nothing, so the
guards are no longer reached that way. They are still the write authority (an UPDATE that reads no column applies no
SELECT policy), so they are tested here alone: the same tests and assertions as in ``test_b4_migration.py``, at the new
head, with only the read policies of 0007 put back (``tenant_only_policies``). The owner-only behaviour is in
``test_b5a_isolation.py``.
"""
from __future__ import annotations

import pytest

from tests.test_b1_migrations import admin_url, scratch  # noqa: F401
from tests.test_b2a_migrations import migrator, ok, run_alembic  # noqa: F401
from tests.test_b4_migration import (login, people, poke,  # noqa: F401
                                     test_a_caller_installed_temp_trigger_cannot_forge_a_cascade,
                                     test_a_direct_non_owner_end_never_waits_on_the_vehicle,
                                     test_a_member_cannot_end_a_conversation_left_open_by_an_out_of_band_archive,
                                     test_a_member_cannot_end_a_stranded_open_call,
                                     test_a_member_cannot_end_anothers_call,
                                     test_a_member_cannot_end_or_change_anothers_conversation,
                                     test_a_non_owner_call_end_needs_this_transactions_conversation_end_and_the_cascade_reason,
                                     test_a_non_owner_conversation_end_needs_this_transactions_archive_and_the_cascade_reason,
                                     test_a_rolled_back_archive_savepoint_admits_nothing,
                                     test_an_archive_inside_savepoints_ends_a_co_members_conversation_and_call,
                                     test_an_internal_cascade_cannot_be_imitated,
                                     test_event_is_refused_for_an_invisible_or_foreign_call,
                                     test_no_principal_cannot_update_a_conversation_or_call,
                                     test_start_call_is_refused_for_an_invisible_or_foreign_conversation,
                                     test_the_guards_never_take_a_stamp_from_the_caller,
                                     test_the_stamps_are_not_writable_by_the_runtime,
                                     test_turn_is_refused_for_an_invisible_or_foreign_call)
from tests.test_b6_migration import made_up_citations, tenant_only_policies

HEAD = "0014_call_bind"  # the store's statements need the columns of 0014 (M2 B5c)


@pytest.fixture
def head(scratch, migrator):
    ok(run_alembic(migrator, "upgrade", HEAD))
    made_up_citations(scratch)
    tenant_only_policies(scratch)
    return migrator
