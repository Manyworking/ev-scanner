#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dixon-Coles 足球預測模型
用法：
    from model.py import DixonColesModel
    model = DixonColesModel(matches_df)
    probs = model.predict(home_team, away_team)
    # probs = {"home": 0.45, "draw": 0.28, "away": 0.27}

依賴：pip install pandas numpy scipy
"""
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.stats import poisson
import json
import os
from datetime import datetime, timedelta

# ========== Dixon-Coles 核心 ==========
class DixonColesModel:
    """
    參數：
    - teams: list of team names
    - attack: 攻擊力 dict
    - defence: 防守力 dict  
    - home_adv: 主場優勢
    - rho: 低比分相關性修正
    """
    
    def __init__(self, matches=None):
        self.teams = []
        self.attack = {}
        self.defence = {}
        self.home_adv = 1.0
        self.rho = 0.0
        self._fitted = False
        self._match_history = matches or []
    
    def _dc_log_likelihood(self, params, goals_home, goals_away, team_home, team_away):
        """DC 模型對數似然函數（要 maximize）"""
        n_teams = len(self.teams)
        attack = params[:n_teams]
        defence = params[n_teams:-2]
        home_adv = params[-2]
        rho = params[-1]
        
        # 防止數值爆炸
        attack = np.clip(attack, 0.01, 5)
        defence = np.clip(defence, 0.01, 5)
        home_adv = np.clip(home_adv, 0.5, 2)
        
        log_like = 0.0
        for gh, ga, th, ta in zip(goals_home, goals_away, team_home, team_away):
            # λ 參數
            lambda_h = attack[th] * defence[ta] * home_adv
            lambda_a = attack[ta] * defence[th]
            
            # 泊松概率
            ph = poisson.pmf(gh, lambda_h)
            pa = poisson.pmf(ga, lambda_a)
            base_prob = ph * pa
            
            # DC 低比分修正
            if gh <= 1 and ga <= 1:
                tau = self._tau(gh, ga, lambda_h, lambda_a, rho)
                base_prob *= tau
            
            log_like += np.log(max(base_prob, 1e-10))
        
        return -log_like  # minimize negative log-likelihood
    
    def _tau(self, x, y, lambda_x, lambda_y, rho):
        """DC 修正因子"""
        if x == 0 and y == 0:
            return 1 - lambda_x * lambda_y * rho
        elif x == 0 and y == 1:
            return 1 + lambda_x * rho
        elif x == 1 and y == 0:
            return 1 + lambda_y * rho
        elif x == 1 and y == 1:
            return 1 - rho
        else:
            return 1.0
    
    def fit(self, matches_df=None, max_iter=1000):
        """
        matches_df columns: date, home_team, away_team, home_goals, away_goals
        """
        df = matches_df if matches_df is not None else self._match_history
        if len(df) < 10:
            raise ValueError("需要至少 10 場比賽數據")
        
        # 提取球隊
        all_teams = list(set(df['home_team']).union(set(df['away_team'])))
        self.teams = all_teams
        n_teams = len(all_teams)
        
        # 球隊 index 映射
        team_to_idx = {t: i for i, t in enumerate(all_teams)}
        idx_home = [team_to_idx[t] for t in df['home_team']]
        idx_away = [team_to_idx[t] for t in df['away_team']]
        
        # 初始參數：attack=1, defence=1, home_adv=1.2, rho=-0.1
        init_params = np.ones(n_teams * 2 + 2)
        init_params[-2] = 1.2   # home_adv
        init_params[-1] = -0.1  # rho（負值 = 低比分偏少）
        
        # 約束：attack 總和 = n_teams（識別性約束）
        constraints = (
            {'type': 'eq', 'fun': lambda p: np.sum(p[:n_teams]) - n_teams}
        )
        
        bounds = [(0.01, 5)] * (n_teams * 2) + [(0.5, 2), (-1, 1)]
        
        # 優化
        result = minimize(
            self._dc_log_likelihood,
            init_params,
            args=(df['home_goals'].values, df['away_goals'].values, idx_home, idx_away),
            method='L-BFGS-B',
            bounds=bounds,
            constraints=constraints,
            options={'maxiter': max_iter}
        )
        
        # 儲存參數
        self.attack = {t: result.x[i] for i, t in enumerate(all_teams)}
        self.defence = {t: result.x[i + n_teams] for i, t in enumerate(all_teams)}
        self.home_adv = result.x[-2]
        self.rho = result.x[-1]
        self._fitted = True
        
        return self
    
    def predict(self, home_team, away_team, max_goals=5):
        """
        預測單場 1X2 概率
        返回: {"home": float, "draw": float, "away": float}
        """
        if not self._fitted:
            raise RuntimeError("模型未訓練，請先 fit()")
        
        if home_team not in self.attack or away_team not in self.attack:
            # 新球隊 fallback：用聯賽平均
            avg_attack = np.mean(list(self.attack.values()))
            avg_defence = np.mean(list(self.defence.values()))
            lambda_h = avg_attack * avg_defence * self.home_adv
            lambda_a = avg_attack * avg_defence
        else:
            lambda_h = self.attack[home_team] * self.defence[away_team] * self.home_adv
            lambda_a = self.attack[away_team] * self.defence[home_team]
        
        # 計算所有比分概率
        prob_matrix = np.zeros((max_goals+1, max_goals+1))
        for i in range(max_goals+1):
            for j in range(max_goals+1):
                ph = poisson.pmf(i, lambda_h)
                pa = poisson.pmf(j, lambda_a)
                prob = ph * pa
                # DC 修正
                if i <= 1 and j <= 1:
                    prob *= self._tau(i, j, lambda_h, lambda_a, self.rho)
                prob_matrix[i][j] = prob
        
        # 歸一化
        total = prob_matrix.sum()
        prob_matrix /= total
        
        # 1X2 概率
        p_home = np.sum(np.diag(prob_matrix))  # 主勝 = 主隊入球 > 客隊
        p_home = sum(prob_matrix[i][j] for i in range(max_goals+1) for j in range(max_goals+1) if i > j)
        p_draw = sum(prob_matrix[i][i] for i in range(max_goals+1))
        p_away = sum(prob_matrix[i][j] for i in range(max_goals+1) for j in range(max_goals+1) if i < j)
        
        # 再歸一化（確保總和=1）
        s = p_home + p_draw + p_away
        return {
            "home": round(p_home / s, 4),
            "draw": round(p_draw / s, 4),
            "away": round(p_away / s, 4)
        }
    
    def save(self, path="dc_model.json"):
        """儲存模型參數"""
        data = {
            "attack": self.attack,
            "defence": self.defence,
            "home_adv": self.home_adv,
            "rho": self.rho,
            "teams": self.teams,
            "updated": datetime.now().isoformat()
        }
        json.dump(data, open(path, "w"), ensure_ascii=False, indent=2)
    
    @classmethod
    def load(cls, path="dc_model.json"):
        """載入模型參數"""
        data = json.load(open(path))
        model = cls()
        model.attack = data["attack"]
        model.defence = data["defence"]
        model.home_adv = data["home_adv"]
        model.rho = data["rho"]
        model.teams = data["teams"]
        model._fitted = True
        return model


# ========== 數據載入（從 The Odds API / 歷史數據） ==========
def load_historical_data(csv_path=None):
    """
    從 CSV 載入歷史數據
    columns: date, home_team, away_team, home_goals, away_goals
    
    如果冇 CSV，可以從 API 拉（需要 scores endpoint）
    """
    if csv_path and os.path.exists(csv_path):
        return pd.read_csv(csv_path, parse_dates=["date"])
    
    # 如果冇本地數據，返回空 DataFrame（會用 fallback）
    return pd.DataFrame(columns=["date", "home_team", "away_team", "home_goals", "away_goals"])


# ========== 整合接口（畀 scanner.py 用） ==========
def get_dc_probabilities(home_team, away_team, league="unknown", model_cache=None):
    """
    畀 scanner.py 直接調用嘅接口
    
    邏輯：
    1. 嘗試載入已訓練嘅模型
    2. 如果模型存在 → 用 DC 預測
    3. 如果模型唔存在 / 球隊未知 → fallback 去水概率
    
    返回: {"home": float, "draw": float, "away": float}
    """
    model_path = f"dc_{league}.json"
    
    try:
        if os.path.exists(model_path):
            model = DixonColesModel.load(model_path)
            probs = model.predict(home_team, away_team)
            return probs
    except Exception as e:
        pass
    
    # Fallback：如果模型唔 work，返 None（scanner 會用去水概率）
    return None


if __name__ == "__main__":
    # 測試
    print("🧪 Dixon-Coles 模型測試")
    
    # 模擬數據
    np.random.seed(42)
    teams = ["Arsenal", "Chelsea", "Liverpool", "Man City", "Man United", "Tottenham"]
    matches = []
    for _ in range(100):
        home = np.random.choice(teams)
        away = np.random.choice([t for t in teams if t != home])
        matches.append({
            "date": datetime.now() - timedelta(days=np.random.randint(1, 365)),
            "home_team": home,
            "away_team": away,
            "home_goals": np.random.poisson(1.5),
            "away_goals": np.random.poisson(1.2)
        })
    
    df = pd.DataFrame(matches)
    model = DixonColesModel()
    model.fit(df)
    
    print(f"✅ 訓練完成")
    print(f"主場優勢: {model.home_adv:.3f}")
    print(f"ρ 參數: {model.rho:.3f}")
    print(f"\n攻擊力排名:")
    for t, v in sorted(model.attack.items(), key=lambda x: x[1], reverse=True):
        print(f"  {t}: {v:.3f}")
    
    # 預測
    probs = model.predict("Arsenal", "Chelsea")
    print(f"\nArsenal vs Chelsea 預測:")
    print(f"  主勝: {probs['home']:.1%}")
    print(f"  和局: {probs['draw']:.1%}")
    print(f"  客勝: {probs['away']:.1%}")
    
    model.save("dc_test.json")
    print("\n💾 模型已儲存")
