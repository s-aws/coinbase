import type {
  MethodParams,
  MethodResults,
  NotificationParams,
} from "./generated/operator-api";

export type OperatorMethod = keyof MethodParams;
export type OperatorNotificationMethod = keyof NotificationParams;

export type ParamsFor<Method extends OperatorMethod> = MethodParams[Method];
export type ResultFor<Method extends OperatorMethod> = MethodResults[Method];
export type NotificationParamsFor<
  Method extends OperatorNotificationMethod,
> = NotificationParams[Method];

export interface PendingRequest<Method extends OperatorMethod> {
  readonly id: string;
  readonly method: Method;
  readonly resolve: (result: ResultFor<Method>) => void;
  readonly reject: (error: Error) => void;
}
