/** Pure availability-response normalization. No identity or commit authority. */
const WEEKDAYS = ['MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY'];
const CHECK_WHITESPACE = new Set(
  '\u0009\u000a\u000b\u000c\u000d\u0020\u0085\u00a0\u1680' +
  '\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a' +
  '\u2028\u2029\u202f\u205f\u3000',
);

export class ResponseValidationError extends Error {}

/** Convert only CRLF/CR; this helper does not trim, count or repair Unicode. */
export function normalizeExplanation(text) {
  if (typeof text !== 'string') throw new ResponseValidationError('Explanation must be a string');
  return text.replace(/\r\n?/g, '\n');
}

/** Count the supplied text as-is, refusing unpaired UTF-16 surrogates.
 * Call normalizeExplanation first when enforcing the response length budget.
 */
export function countCodePoints(text) {
  if (typeof text !== 'string') throw new ResponseValidationError('Explanation must be a string');
  let count = 0;
  for (const character of text) {
    const point = character.codePointAt(0);
    if (point >= 0xD800 && point <= 0xDFFF) {
      throw new ResponseValidationError('Explanation contains malformed Unicode');
    }
    count += 1;
  }
  return count;
}

/** Return fresh canonical transport data. Extra keys currently remain unread;
 * unknown-key policy and refusal ordering are not public contracts.
 */
export function validateResponse(input) {
  if (input === null || typeof input !== 'object' || Array.isArray(input)) {
    throw new ResponseValidationError('Response must be an object');
  }
  for (const field of ['answerKind', 'weekdays', 'explanation', 'firstEver']) {
    if (!Object.hasOwn(input, field)) throw new ResponseValidationError('A required response field is missing');
  }
  const {answerKind, weekdays, firstEver} = input;
  if (answerKind !== 'weekdays' && answerKind !== 'none_available') {
    throw new ResponseValidationError('Invalid answer kind');
  }
  if (!Array.isArray(weekdays)) throw new ResponseValidationError('Weekdays must be an array');
  const selected = new Set();
  for (const day of weekdays) {
    if (typeof day !== 'string' || !WEEKDAYS.includes(day) || selected.has(day)) {
      throw new ResponseValidationError('Unknown or duplicate weekday');
    }
    selected.add(day);
  }
  if ((answerKind === 'weekdays' && (selected.size < 1 || selected.size > 5)) ||
      (answerKind === 'none_available' && selected.size !== 0)) {
    throw new ResponseValidationError('Answer kind and weekdays disagree');
  }
  if (typeof firstEver !== 'boolean') throw new ResponseValidationError('First-ever answer must be a Boolean');
  const explanation = normalizeExplanation(input.explanation);
  if (countCodePoints(explanation) > 1000) throw new ResponseValidationError('Explanation exceeds the code-point limit');
  let start = 0;
  let end = explanation.length;
  while (start < end && CHECK_WHITESPACE.has(explanation[start])) start += 1;
  while (end > start && CHECK_WHITESPACE.has(explanation[end - 1])) end -= 1;
  const check = explanation.slice(start, end).replace(/[A-Z]/g, letter => String.fromCharCode(letter.charCodeAt(0) + 32));
  if (!check) throw new ResponseValidationError('Explanation is required');
  if (['none', 'n/a', '\u7121'].includes(check) && selected.size !== 5) {
    throw new ResponseValidationError('An explanation is required for unavailable weekdays');
  }
  return {answerKind, weekdays: WEEKDAYS.filter(day => selected.has(day)), explanation, firstEver};
}
