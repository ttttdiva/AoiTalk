"""
LLMベースSpotify自動キューキーワード検出器
"""

from typing import Optional
from ....llm.text_records import bounded_lines, log_dropped, read_records
from ..base import LLMKeywordDetector, KeywordDetectionResult, KeywordAction


class SpotifyLLMKeywordDetector(LLMKeywordDetector):
    """LLMを使用するSpotify自動キュー検出器"""
    
    def __init__(self, enabled: bool = True, llm_client=None, config=None):
        """
        初期化
        
        Args:
            enabled: 有効/無効フラグ
            llm_client: LLMクライアント
        """
        super().__init__("spotify", enabled, llm_client)
        self.config = config
        self.integration_enabled = self._read_integration_enabled(config) if config is not None else True
        
        # 検出対象キーワード
        self.keywords = [
            "自動追加", "自動キュー", "自動で追加", "自動で流して",
            "自動でキュー", "自動でキューに", "オートキュー"
        ]
        
        self.extraction_prompt = """Spotify自動キューの依頼を読み、次の形で検索語を抜き出してください。
アーティスト: 名前
ジャンル: ジャンル名
停止や対象外の場合は「操作: 停止」または「操作: 対象外」。"""

    def detect(self, text: str) -> KeywordDetectionResult:
        """
        テキストからSpotify自動キューのキーワードを検出
        
        Args:
            text: 入力テキスト
            
        Returns:
            検出結果
        """
        if not self.enabled or not self.integration_enabled:
            return KeywordDetectionResult()
        
        text_lower = text.lower()
        
        # 基本的なキーワード存在チェック
        has_auto_queue = any(keyword in text_lower for keyword in self.keywords)
        has_stop = "停止" in text_lower and ("自動キュー" in text_lower or "オートキュー" in text_lower)
        
        if not has_auto_queue and not has_stop:
            return KeywordDetectionResult()
        
        source = bounded_lines(text.splitlines(), 4_000)
        if source and self.llm_client:
            reply = self._extract_with_llm(source, self.extraction_prompt)
            fields = {"アーティスト": "artist", "ジャンル": "genre", "操作": "action"}
            for kind, value in read_records(reply or "", fields, job="spotify_queue"):
                if kind == "action":
                    if value == "対象外":
                        return KeywordDetectionResult()
                    if value != "停止":
                        log_dropped("spotify_queue", 1)
                        continue
                    return KeywordDetectionResult(
                        detected=True, action=KeywordAction.STOP, tool_name=self.tool_name,
                        parameters={"action": "stop"},
                    )
                return KeywordDetectionResult(
                    detected=True, action=KeywordAction.PROCESS, tool_name=self.tool_name,
                    parameters={"action": "start", "search_query": value, "search_type": kind, "confidence": 0.8},
                )

        # LLM抽出が失敗した場合、従来の正規表現ベースにフォールバック
        fallback_result = self._fallback_extraction(text, text_lower)
        if fallback_result:
            return fallback_result
        
        return KeywordDetectionResult()
    
    def process(self, result: KeywordDetectionResult) -> Optional[str]:
        """
        検出されたキーワードを処理
        
        Args:
            result: 検出結果
            
        Returns:
            処理結果メッセージ
        """
        if not result.detected or not self.integration_enabled:
            return None
        
        try:
            # Spotify自動キューマネージャーを取得
            from ..spotify.auto_queue_manager import get_auto_queue_manager
            manager = get_auto_queue_manager()
            
            if result.action == KeywordAction.STOP:
                manager.stop_auto_queue()
                return "Spotify自動キューを停止しました"
            elif result.action == KeywordAction.PROCESS:
                search_query = result.parameters.get("search_query")
                search_type = result.parameters.get("search_type", "artist")
                
                if search_query:
                    # 設定から除外ウィンドウパラメータを読み込む
                    kwargs = {}
                    try:
                        from ....config import Config
                        config = Config()
                        auto_queue_config = config.get('keyword_detection', {}).get('spotify', {}).get('auto_queue', {})
                        
                        if 'exclude_window_size' in auto_queue_config:
                            kwargs['exclude_window_size'] = auto_queue_config['exclude_window_size']
                        if 'exclude_hours' in auto_queue_config:
                            kwargs['exclude_hours'] = auto_queue_config['exclude_hours']
                    except Exception as e:
                        print(f"[Spotify検出器] 設定読み込みエラー: {e}")
                    
                    # ユーザーとキャラクター情報を追加（利用可能な場合）
                    kwargs['user_id'] = 'default'  # 実際の実装ではコンテキストから取得
                    kwargs['character_name'] = 'default'  # 実際の実装ではコンテキストから取得
                    kwargs['search_type'] = search_type  # 検索タイプを追加
                    
                    manager.start_auto_queue(search_query, **kwargs)
                    confidence = result.parameters.get("confidence", 0.8)
                    search_type_jp = {"artist": "アーティスト", "genre": "ジャンル"}.get(search_type, search_type)
                    return f"「{search_query}」（{search_type_jp}）で自動キューを開始しました（信頼度: {confidence:.2f}）"
            
        except Exception as e:
            print(f"[Spotify検出器] 処理エラー: {e}")
            return f"Spotify自動キューの処理中にエラーが発生しました: {e}"
        
        return None
    
    def _fallback_extraction(self, text: str, text_lower: str) -> Optional[KeywordDetectionResult]:
        """
        正規表現ベースのフォールバック抽出
        
        Args:
            text: 入力テキスト
            text_lower: 小文字変換済みテキスト
            
        Returns:
            検出結果
        """
        # 停止キーワードチェック
        if "自動キュー" in text_lower and "停止" in text_lower:
            return KeywordDetectionResult(
                detected=True,
                action=KeywordAction.STOP,
                tool_name=self.tool_name,
                parameters={"action": "stop"},
                bypass_llm=True
            )
        
        # 自動キュー開始キーワードチェック
        if "自動" in text_lower and "キュー" in text_lower:
            # 簡単なクエリ抽出を試行
            import re
            patterns = [
                r'(.+?)を?自動キュー',
                r'(.+?)を?自動で追加',
                r'(.+?)を?自動でキューに'
            ]
            
            for pattern in patterns:
                match = re.search(pattern, text)
                if match:
                    query = match.group(1).strip()
                    if len(query) > 2:
                        return KeywordDetectionResult(
                            detected=True,
                            action=KeywordAction.PROCESS,
                            tool_name=self.tool_name,
                            parameters={
                                "action": "start",
                                "search_query": query,
                                "search_type": "artist",  # フォールバックではアーティストと仮定
                                "confidence": 0.6  # フォールバックの場合は低めの信頼度
                            },
                            bypass_llm=True
                        )
        
        return None

    @staticmethod
    def _read_integration_enabled(config) -> bool:
        """Read integrations.spotify.enabled and fail closed on missing state."""

        if isinstance(config, dict):
            value = config
            for part in ("integrations", "spotify", "enabled"):
                if not isinstance(value, dict) or part not in value:
                    return False
                value = value[part]
            return bool(value)
        getter = getattr(config, "get", None)
        if callable(getter):
            try:
                value = getter("integrations.spotify.enabled", None)
                return bool(value) if value is not None else False
            except Exception:
                return False
        return False
