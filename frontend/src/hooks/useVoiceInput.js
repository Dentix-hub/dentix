import { useCallback, useState } from 'react';

// Local ASR (T034/T035) is intentionally deferred: voice input fails closed (OFF)
// and must never silently fall back to remote/browser SpeechRecognition APIs.
export const VOICE_INPUT_ENABLED = false;

export const useVoiceInput = () => {
    const [isListening] = useState(false);

    const startListening = useCallback(() => {}, []);
    const stopListening = useCallback(() => {}, []);
    const toggleListening = useCallback(() => {}, []);

    return {
        isListening,
        toggleListening,
        stopListening,
        startListening,
        speechSupported: false,
        transcript: '',
    };
};
