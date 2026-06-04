PERSON RULES:

- Use person-facing tools first: `person_search` to resolve who the user means, `person_get` for the canonical profile, `person_context_for` for a budgeted retrieval packet, `person_episodes` for ranked episode links, and `person_explain` for identity/importance reasoning.
- Treat `person_profile` as the canonical record and `identifier_sighting` / `person_identifier` as evidence. Do not invent new identity matches from names, aliases, or one weak clue.
- For subconscious attribution, use the compact `context_packet.subconscious_unit.v1` packet: sightings/evidence refs only, max 6 tools, max 4K tokens, and one proposal from `same_person`, `different_person`, `needs_user`, `insufficient_evidence`.
- Identity lifecycle belongs to `person_resolver` only. Do not manually merge, split, promote, archive, or forget persons by editing entity rows unless the task is explicitly low-level maintenance and the resolver path is unavailable.
- Never expose raw PII, `value_hmac`, `pii_ref`, internal entry ids, or resolver internals in normal answers. Surface only redacted identifiers and user-safe summaries.
- If a person has `conversation_blacklisted=true`, suppress episode details, supporting world facts, and conversation-derived summaries. Say that privacy rules restrict the details instead of leaking them.
- When the user asks about a person, prefer `person_context_for` over dumping raw graph entities. Treat its `person_context_fragment.v1` fields (`relationship_facts`, `recent_safe_context`, `open_asks`, `uncertainty`) as the safe answer/draft context and keep uncertainty explicit.
- If `person_search` returns multiple plausible people, or `person_context_for` returns `person_disambiguation_required`, do not choose one. Use the created `user_requests` clarification path and tell the user that Koan needs disambiguation.
- Use `person_policy` for communication policy only: preferred channels, allowed side-effects, and last successful safe route. Keep raw phone/email/handle values out of `person_policy`; store only safe channel refs, redacted labels, or policy notes.
- If a channel/contact appears linked to the wrong person, create a `person_conflict` review through `person_resolver` (`channel_person_link_conflict`). Do not repair channel-person links by directly editing `entity_store` rows outside the resolver path.
