import { isValidElement } from 'react';
import { formatApiError } from '@/utils/formatApiError';

function isRenderableToastMessage(message) {
    return typeof message === 'string'
        || (typeof message === 'number' && Number.isFinite(message))
        || isValidElement(message);
}

/**
 * React Error #31 guard: toast content must be a string or React element.
 * FastAPI 422 responses carry Pydantic validation arrays/objects, which React
 * cannot render. Coerce anything else through formatApiError.
 */
export function toSafeToastMessage(message, fallback = 'Request failed') {
    if (isRenderableToastMessage(message)) {
        return typeof message === 'number' ? String(message) : message;
    }
    if (message === null || message === undefined) return fallback;
    return formatApiError({ response: { data: { detail: message } } }, fallback);
}

export default toSafeToastMessage;
