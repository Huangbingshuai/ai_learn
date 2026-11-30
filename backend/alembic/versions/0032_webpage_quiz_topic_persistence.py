"""Keep webpage quizzes in the question bank and recover active attempts."""

from alembic import op

revision = "0032_webpage_topics"
down_revision = "0031_generation_rejected_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO saved_topics (
            user_id, topic_key, title, original_input, scope, evidence,
            retrieval_plan, evidence_at, updated_at
        )
        SELECT
            q.user_id,
            q.topic_key,
            q.topic_title,
            CASE WHEN length(source_page.url) <= 300 THEN source_page.url ELSE NULL END,
            '网页正文',
            q.evidence,
            NULL,
            q.created_at,
            q.created_at
        FROM quizzes AS q
        JOIN generation_jobs AS j ON j.id = q.job_id
        CROSS JOIN LATERAL (
            SELECT evidence_item->>'sourceUrl' AS url
            FROM jsonb_array_elements(q.evidence) AS items(evidence_item)
            WHERE evidence_item->>'sourceType' = 'webpage'
              AND evidence_item->>'sourceUrl' IS NOT NULL
            LIMIT 1
        ) AS source_page
        WHERE j.source = 'WEBPAGE'
          AND NOT EXISTS (
              SELECT 1 FROM saved_topics AS s
              WHERE s.user_id = q.user_id AND s.topic_key = q.topic_key
          )
        """
    )
    op.execute(
        """
        UPDATE attempts AS a
        SET status = 'ACTIVE'
        FROM quizzes AS q
        JOIN generation_jobs AS j ON j.id = q.job_id
        JOIN saved_topics AS s ON s.user_id = q.user_id AND s.topic_key = q.topic_key
        WHERE a.quiz_id = q.id
          AND a.purpose = 'LEARNING'
          AND a.status = 'ABANDONED'
          AND q.expires_at > now()
          AND a.answered_count < jsonb_array_length(q.content->'questions')
          AND NOT EXISTS (SELECT 1 FROM records AS r WHERE r.attempt_id = a.id)
          AND j.source = 'WEBPAGE'
        """
    )


def downgrade() -> None:
    # The repair preserves real answers and may be used immediately after upgrade.
    # Removing these saved topics or re-abandoning attempts would destroy user state.
    pass
