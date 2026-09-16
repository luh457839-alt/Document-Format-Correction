export class AgentError extends Error {
  code: string;
  retryable: boolean;
  cause?: unknown;

  constructor(input: { code: string; message: string; retryable: boolean; cause?: unknown }) {
    super(input.message);
    this.name = "AgentError";
    this.code = input.code;
    this.retryable = input.retryable;
    this.cause = input.cause;
  }
}

export interface AppErrorInfo {
  code: string;
  message: string;
  retryable: boolean;
}

export function asAppError(error: unknown, fallbackCode: string): AppErrorInfo {
  if (error instanceof AgentError) {
    return {
      code: error.code,
      message: error.message,
      retryable: error.retryable
    };
  }
  if (error && typeof error === "object") {
    const candidate = error as { code?: unknown; message?: unknown; retryable?: unknown; info?: unknown };
    if (candidate.info && typeof candidate.info === "object") {
      const info = candidate.info as { code?: unknown; message?: unknown; retryable?: unknown };
      if (typeof info.code === "string" && typeof info.message === "string") {
        return {
          code: info.code,
          message: info.message,
          retryable: typeof info.retryable === "boolean" ? info.retryable : false
        };
      }
    }
    if (typeof candidate.code === "string" && typeof candidate.message === "string") {
      return {
        code: candidate.code,
        message: candidate.message,
        retryable: typeof candidate.retryable === "boolean" ? candidate.retryable : false
      };
    }
  }
  return {
    code: fallbackCode,
    message: error instanceof Error ? error.message : String(error),
    retryable: false
  };
}
