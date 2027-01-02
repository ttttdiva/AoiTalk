// 個人版の機能の画面が使う型。共有の型に、個人版だけの経路の型を足したもの。
import type { components as shared } from "./api-types.gen";
import type { components as personal } from "./api-types.personal.gen";

export type components = { schemas: shared["schemas"] & personal["schemas"] };
