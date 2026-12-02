import os
from pathlib import Path

import pandas as pd
import numpy as np
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
from datetime import datetime, timedelta
import yfinance as yf
from dotenv import load_dotenv

from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import Tool


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


# ==================== 数据获取 ====================
class MarketDataService:
    """市场数据服务"""

    def fetch_stock_data(
        self,
        symbol: str,
        period: str = "1y"
    ) -> pd.DataFrame:
        """获取股票数据"""
        ticker = yf.Ticker(symbol)
        df = ticker.history(period=period)

        # 计算基础指标
        df['Returns'] = df['Close'].pct_change()
        df['MA20'] = df['Close'].rolling(window=20).mean()
        df['MA50'] = df['Close'].rolling(window=50).mean()
        df['RSI'] = self._calculate_rsi(df['Close'])

        return df.dropna()

    def _calculate_rsi(self, prices: pd.Series, period: int = 14) -> pd.Series:
        """计算RSI指标"""
        delta = prices.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()

        rs = gain / loss
        rsi = 100 - (100 / (1 + rs))
        return rsi

# ==================== 技术分析Agent ====================
class TechnicalAnalysisAgent:
    """技术分析Agent"""


    def __init__(self, llm: ChatOpenAI):
        self.llm = llm
        self.prompt = ChatPromptTemplate.from_messages([
        ("system", """你是一个专业的技术分析专家。
        
            根据以下数据进行分析：
            - 价格走势
            - 均线系统
            - 技术指标（RSI、MACD等）
            - 成交量
        
            给出：技术面评级（买入/持有/卖出）和理由。"""),
            ("human", "{data}")
        ])


    def analyze(self, df: pd.DataFrame) -> Dict:
        """技术分析"""

        latest = df.iloc[-1]

        signals = []

        # 均线信号
        if latest['MA20'] > latest['MA50']:
            signals.append("短期均线向上，看涨信号")
        else:
            signals.append("短期均线向下，看跌信号")

        # RSI信号
        if latest['RSI'] > 70:
            signals.append("RSI超买，可能回调")
        elif latest['RSI'] < 30:
            signals.append("RSI超卖，可能反弹")

        # 趋势信号
        recent_trend = df['Close'].tail(20).pct_change().sum()
        if recent_trend > 0.05:
            signals.append("近期上涨趋势强劲")
        elif recent_trend < -0.05:
            signals.append("近期下跌趋势明显")

        return {
            "signals": signals,
            "price": latest['Close'],
            "ma20": latest['MA20'],
            "ma50": latest['MA50'],
            "rsi": latest['RSI'],
            "rating": self._get_rating(signals)
        }

    def _get_rating(self, signals: List[str]) -> str:
        """根据信号给出评级"""
        bullish = sum(1 for s in signals if "看涨" in s or "上涨" in s or "超卖" in s)
        bearish = sum(1 for s in signals if "看跌" in s or "下跌" in s or "超买" in s)

        if bullish > bearish:
            return "买入"
        elif bearish > bullish:
            return "卖出"
        return "持有"

# ==================== 风险评估Agent ====================
class RiskAssessmentAgent:
    """风险评估Agent"""

    def assess(self, df: pd.DataFrame, position_size: float) -> Dict:
        """评估投资风险"""

        returns = df['Returns'].dropna()

        # 计算风险指标
        volatility = returns.std() * np.sqrt(252)  # 年化波动率
        var_95 = returns.quantile(0.05) * position_size  # 95% VaR
        max_drawdown = self._calculate_max_drawdown(df['Close'])
        sharpe_ratio = (returns.mean() * 252) / (returns.std() * np.sqrt(252))

        return {
            "volatility": f"{volatility * 100:.2f}%",
            "var_95": f"最大可能损失 {abs(var_95):.2f}元 (95%置信度)",
            "max_drawdown": f"{max_drawdown * 100:.2f}%",
            "sharpe_ratio": f"{sharpe_ratio:.2f}",
            "risk_level": self._get_risk_level(volatility)
        }

    def _calculate_max_drawdown(self, prices: pd.Series) -> float:
        """计算最大回撤"""
        rolling_max = prices.expanding().max()
        drawdown = (prices - rolling_max) / rolling_max
        return abs(drawdown.min())

    def _get_risk_level(self, volatility: float) -> str:
        """获取风险等级"""
        if volatility < 0.2:
            return "低风险"
        elif volatility < 0.4:
            return "中等风险"
        return "高风险"

# ==================== 主金融Agent ====================
class FinancialAnalysisAgent:
    """金融分析主Agent"""

    def __init__(self, api_key: str):
        resolved_api_key = (api_key or "").strip()
        if not resolved_api_key or resolved_api_key.startswith("your-"):
            resolved_api_key = (os.getenv("LLM_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or "").strip()
        self.llm = ChatOpenAI(
            api_key=resolved_api_key,
            base_url=os.getenv("LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
            model=os.getenv("LLM_MODEL_ID") or os.getenv("DASHSCOPE_MODEL") or "qwen-plus",
        )
        self.data_service = MarketDataService()
        self.technical_agent = TechnicalAnalysisAgent(self.llm)
        self.risk_agent = RiskAssessmentAgent()

        # 定义工具
        self.tools = [
            Tool(
                name="FetchData",
                func=self._fetch_data_wrapper,
                description="获取股票历史数据，输入股票代码和周期"
            ),
            Tool(
                name="TechnicalAnalysis",
                func=self._technical_analysis_wrapper,
                description="进行技术分析，返回买卖信号"
            ),
            Tool(
                name="RiskAssessment",
                func=self._risk_assessment_wrapper,
                description="评估投资风险，返回风险指标"
            )
        ]

    def _fetch_data_wrapper(self, input: str) -> str:
        """工具包装器"""
        try:
            parts = input.split()
            symbol = parts[0]
            period = parts[1] if len(parts) > 1 else "1y"

            df = self.data_service.fetch_stock_data(symbol, period)
            return f"获取到 {len(df)} 条数据，最新价格: {df['Close'].iloc[-1]:.2f}"
        except Exception as e:
            return f"获取数据失败: {str(e)}"

    def _technical_analysis_wrapper(self, input: str) -> str:
        """技术分析包装器"""
        # 这里简化实现，实际应该存储之前获取的数据
        return "技术分析已完成，请查看结果"

    def _risk_assessment_wrapper(self, input: str) -> str:
        """风险评估包装器"""
        return "风险评估已完成，请查看结果"

    def analyze_stock(self, symbol: str, position_size: float = 10000) -> Dict:
        """完整分析一只股票"""

        df = self.data_service.fetch_stock_data(symbol)
        if df.empty:
            raise ValueError(f"未获取到 {symbol} 的历史数据")

        technical = self.technical_agent.analyze(df)
        risk = self.risk_agent.assess(df, position_size)
        # 4. 综合建议
        recommendation = self._generate_recommendation(technical, risk)

        return {
            "symbol": symbol,
            "current_price": technical["price"],
            "technical": technical,
            "risk": risk,
            "recommendation": recommendation
        }

    def _generate_recommendation(
        self,
        technical: Dict,
        risk: Dict
    ) -> Dict:
        """生成投资建议"""

        rating = technical["rating"]
        risk_level = risk["risk_level"]

        # 风险调整建议
        if risk_level == "高风险" and rating == "买入":
            rating = "谨慎买入"

        return {
            "action": rating,
            "confidence": self._calculate_confidence(technical, risk),
            "reasoning": f"技术面: {rating}, 风险等级: {risk_level}"
        }

    def _calculate_confidence(self, technical: Dict, risk: Dict) -> float:
        """计算建议置信度"""
        # 简化计算
        base_confidence = 0.7

        # RSI极值时提高置信度
        if technical["rsi"] > 70 or technical["rsi"] < 30:
            base_confidence += 0.1

        # 低风险时提高置信度
        if risk["risk_level"] == "低风险":
            base_confidence += 0.1

        return min(0.95, base_confidence)


# ==================== 使用示例 ====================
if __name__ == '__main__':
    agent = FinancialAnalysisAgent(api_key="your-key")
    result = agent.analyze_stock("AAPL", position_size=10000)
    print(result)
