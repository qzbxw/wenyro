/**
 * Human-readable messages for the backend's structured draw/constraint
 * failures — 422 {"detail": {code, participant_id, detail}} from
 * app/services/draw_engine.py (codes: duplicate_participants,
 * too_few_participants, unknown_participant, self_assignment,
 * duplicate_forced_outgoing, duplicate_forced_incoming,
 * forced_conflicts_excluded, no_solution) plus the string 409s rooms.py
 * raises for constraint business state (constraint_already_exists,
 * room_not_in_lobby).
 *
 * Every branch is keyed off ApiError.code/detail — never guessed.
 */

import { ApiError } from './api';

/**
 * Map a rooms/constraints ApiError to Russian UI text.
 * `nameOf` resolves a participant_id to a display name when the payload
 * carries one (null → the generic phrasing without a name).
 */
export function drawErrorMessage(err: unknown, nameOf: (id: string) => string | null): string {
	if (!(err instanceof ApiError)) {
		return 'Сервис недоступен — проверьте соединение и попробуйте ещё раз.';
	}
	const name = err.participantId !== null ? nameOf(err.participantId) : null;
	if (err.code !== null) {
		switch (err.code) {
			case 'too_few_participants':
				return 'Для жеребьёвки нужно минимум 3 участника.';
			case 'self_assignment':
				return 'Нельзя свести участника с самим собой.';
			case 'duplicate_forced_outgoing':
				return `${name ?? 'Этот участник'} уже сводят с кем-то — у одного дарителя может быть только одна сведённая пара.`;
			case 'duplicate_forced_incoming':
				return `${name ?? 'Этот участник'} уже получает подарок от назначенного дарителя — повторно свести нельзя.`;
			case 'forced_conflicts_excluded':
				return 'Эту пару нельзя одновременно свести и запретить — уберите одно из правил.';
			case 'unknown_participant':
				return 'В правиле упомянут не участник этой комнаты — обновите страницу.';
			case 'no_solution':
				return 'С такими правилами жеребьёвка не сходится — ослабьте запреты или уберите часть сведённых пар.';
			case 'duplicate_participants':
				return 'Список участников повреждён — обновите страницу.';
		}
	}
	switch (err.detail) {
		case 'constraint_already_exists':
			return 'Правило для этой пары уже существует.';
		case 'room_not_in_lobby':
			return 'Жеребьёвка уже проведена — правила больше не меняются.';
		case 'room_not_drawn':
			return 'Жеребьёвка ещё не проведена.';
		default:
			return 'Не получилось — сервис недоступен или произошла ошибка, попробуйте ещё раз.';
	}
}
