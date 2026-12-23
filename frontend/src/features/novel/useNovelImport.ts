import { useEffect, useRef, useState } from "react";

import {
  importNovel,
  toNovelApiError,
  type NovelApiError,
  type NovelImportResult,
} from "@/api/novel";
import { defaultNovelTitle, validateTxtFile } from "@/features/novel/novelUtils";

export type NovelImportPhase = "choose" | "submitting" | "needsFormat" | "submittingSample";

export interface UseNovelImportOptions {
  onImported?: (result: NovelImportResult) => void;
}

export interface NovelImportController {
  phase: NovelImportPhase;
  step: 1 | 2;
  busy: boolean;
  file: File | null;
  title: string;
  author: string;
  encoding: string;
  sample: string;
  error: string | null;
  errorCode: string | null;
  chooseFile: (file: File | null) => void;
  setTitle: (value: string) => void;
  setAuthor: (value: string) => void;
  setEncoding: (value: string) => void;
  setSample: (value: string) => void;
  submit: () => Promise<void>;
  submitSample: () => Promise<void>;
  goBack: () => void;
  cancel: () => void;
  reset: () => void;
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

function importErrorMessage(error: NovelApiError): string {
  if (error.code === "ENCODING_ERROR") {
    return `${error.message} 可在上方手动选择文本编码后重试。`;
  }
  return error.message;
}

export function useNovelImport({ onImported }: UseNovelImportOptions = {}): NovelImportController {
  const [phase, setPhase] = useState<NovelImportPhase>("choose");
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitleState] = useState("");
  const [author, setAuthor] = useState("");
  const [encoding, setEncoding] = useState("");
  const [sample, setSampleState] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);

  const aliveRef = useRef(true);
  const busyRef = useRef(false);
  const titleTouchedRef = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);
  const onImportedRef = useRef(onImported);

  useEffect(() => {
    onImportedRef.current = onImported;
  }, [onImported]);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      controllerRef.current?.abort();
    };
  }, []);

  const busy = phase === "submitting" || phase === "submittingSample";
  const step = phase === "needsFormat" || phase === "submittingSample" ? 2 : 1;

  function clearError() {
    setError(null);
    setErrorCode(null);
  }

  function clearState() {
    setPhase("choose");
    setFile(null);
    setTitleState("");
    setAuthor("");
    setEncoding("");
    setSampleState("");
    setError(null);
    setErrorCode(null);
    titleTouchedRef.current = false;
  }

  function chooseFile(nextFile: File | null) {
    if (busyRef.current) return;
    clearError();
    setPhase("choose");
    setSampleState("");
    if (!nextFile) {
      setFile(null);
      return;
    }
    const validation = validateTxtFile(nextFile);
    if (validation) {
      setFile(null);
      setError(validation);
      setErrorCode("INVALID_FILE");
      return;
    }
    setFile(nextFile);
    if (!titleTouchedRef.current) setTitleState(defaultNovelTitle(nextFile.name));
  }

  function setTitle(value: string) {
    titleTouchedRef.current = true;
    setTitleState(value);
    clearError();
  }

  function updateAuthor(value: string) {
    setAuthor(value);
    clearError();
  }

  function updateEncoding(value: string) {
    setEncoding(value);
    clearError();
  }

  function updateSample(value: string) {
    setSampleState(value);
    clearError();
  }

  async function submit() {
    if (busyRef.current || !file) return;
    const validation = validateTxtFile(file);
    if (validation) {
      setError(validation);
      setErrorCode("INVALID_FILE");
      return;
    }
    busyRef.current = true;
    const abortController = new AbortController();
    controllerRef.current = abortController;
    clearError();
    setPhase("submitting");
    try {
      const result = await importNovel(
        file,
        {
          title: title.trim() || undefined,
          author: author.trim() || undefined,
          encoding: encoding || undefined,
        },
        abortController.signal,
      );
      if (!aliveRef.current) return;
      clearState();
      onImportedRef.current?.(result);
    } catch (caught) {
      if (isAbortError(caught) || !aliveRef.current) return;
      const apiError = toNovelApiError(caught);
      if (apiError.code === "NEEDS_CHAPTER_FORMAT") {
        setPhase("needsFormat");
        clearError();
      } else {
        setPhase("choose");
        setError(importErrorMessage(apiError));
        setErrorCode(apiError.code);
      }
    } finally {
      busyRef.current = false;
      if (controllerRef.current === abortController) controllerRef.current = null;
    }
  }

  async function submitSample() {
    if (busyRef.current || !file) return;
    const trimmedSample = sample.trim();
    if (!trimmedSample) return;
    busyRef.current = true;
    const abortController = new AbortController();
    controllerRef.current = abortController;
    clearError();
    setPhase("submittingSample");
    try {
      const result = await importNovel(
        file,
        {
          title: title.trim() || undefined,
          author: author.trim() || undefined,
          encoding: encoding || undefined,
          samples: [trimmedSample],
        },
        abortController.signal,
      );
      if (!aliveRef.current) return;
      clearState();
      onImportedRef.current?.(result);
    } catch (caught) {
      if (isAbortError(caught) || !aliveRef.current) return;
      const apiError = toNovelApiError(caught);
      setPhase("needsFormat");
      setError(importErrorMessage(apiError));
      setErrorCode(apiError.code);
    } finally {
      busyRef.current = false;
      if (controllerRef.current === abortController) controllerRef.current = null;
    }
  }

  function goBack() {
    if (busyRef.current) return;
    setPhase("choose");
    clearError();
  }

  function reset() {
    if (busyRef.current) return;
    clearState();
  }

  return {
    phase,
    step,
    busy,
    file,
    title,
    author,
    encoding,
    sample,
    error,
    errorCode,
    chooseFile,
    setTitle,
    setAuthor: updateAuthor,
    setEncoding: updateEncoding,
    setSample: updateSample,
    submit,
    submitSample,
    goBack,
    cancel: reset,
    reset,
  };
}
