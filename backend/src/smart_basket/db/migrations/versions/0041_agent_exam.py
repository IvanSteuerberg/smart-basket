"""How the agents did in their exams, for the BI (decision 0041).

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-25

The scores are measured outside the app, with sets sealed before the agent was run on them; the
seed keeps them (`agent_exams_es.json`) so a clean clone shows the same panel.
"""

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table agent_exam (
            agent text not null check (agent in ('recommender', 'reader', 'watcher', 'catalog')),
            exam text not null,
            variant text not null,
            blind boolean not null,
            taken_on date not null,
            cases integer not null check (cases > 0),
            solved integer not null check (solved between 0 and cases),
            p50_ms integer,
            p95_ms integer,
            note text not null default '',
            primary key (agent, exam, variant)
        )
        """
    )
    # The interval of Wilson at 95 %, the one the documents give next to every score.
    op.execute(
        """
        create view bi.v_agent_exam as
        select e.agent, e.exam, e.variant, e.blind, e.taken_on, e.cases, e.solved,
               round(e.solved::numeric / e.cases, 4) as solved_share,
               round(((p + z * z / (2 * n) - z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)))
                      / (1 + z * z / n))::numeric, 4) as low_95,
               round(((p + z * z / (2 * n) + z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)))
                      / (1 + z * z / n))::numeric, 4) as high_95,
               e.p50_ms, e.p95_ms, e.note
        from agent_exam e
        cross join lateral (
            select e.solved::float / e.cases as p, e.cases::float as n, 1.96::float as z
        ) w
        """
    )
    op.execute(
        """
        create view bi.v_agent_order as
        select r.id as run_id, r.created_at, s.step_number, s.latency_ms,
               split_part(s.chosen_action, ':', 1) as action,
               s.used_default, s.error is not null as has_error
        from bi.v_agent_run r join agent_step s on s.run_id = r.id
        where r.agent_name = 'recommender' and not r.is_ablation
        """
    )


def downgrade() -> None:
    op.execute("drop view if exists bi.v_agent_order")
    op.execute("drop view if exists bi.v_agent_exam")
    op.execute("drop table if exists agent_exam")
