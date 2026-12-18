# 概率系统设计总览

TaskLoot 全部核心随机系统的概率设计。开箱系统的详细公式见 [开箱系统概率设计](chest-opening-probabilities.md)。文档索引见 [README.md](README.md)。

> 范围:开奖系统(`src/reward_system.py`)、开箱系统(`src/chest_opening.py`)、视觉宝箱条(`src/ui/roll_bar.py`)、老虎机奖励(`src/ui/slot_machine.py`)。音效与小游戏的概率不在此文档。

---

## 1. 随机性总览

| 系统 | 随机来源 | 分布 | 触发 | 意图 |
|------|----------|------|------|------|
| 开奖周期 | `start_new_roll_cycle` | 均匀 6-14 操作 | 每次开奖后 | 节奏不可预测 |
| 开奖概率 | `reshuffle_roll_params` | 截断对数正态 | 每 10 分钟重抽 | 概率动态漂移 |
| 掉落判定 | `maybe_roll` | 伯努利(金币/钻石独立) | 开奖点 | 奖励多样化 |
| 金额 | `maybe_roll` | 截断对数正态 | 命中时 | 多数低值偶发高值 |
| 暴击 | `maybe_roll` | 8% 命中 + 对数正态倍率 | 命中后 | 大奖记忆深 |
| 分段颜色 | `generate_segment_colors` | 均匀色相 | 新周期 | 视觉新鲜 |
| 开箱·字母数 | `generate_open_result` | 几何 p=0.5(0-∞) | 开箱 | 数量右偏 |
| 开箱·字母稀有度 | `generate_open_result` | 加权(5×5 表) | 每字母 | 宝箱越稀有越高档 |
| 开箱·货币 | `generate_open_result` | 伯努利 + 对数正态(0-∞) | 开箱 | 均值分层 + 无限尾 |
| 宝箱条·周期 | `_ease_span_for_cycle` | 确定性算法(258-342s) | 每视觉周期 | 无随机可复现 |
| 宝箱条·检查点 | `_cycle_checkpoints` | 固定终点 1.0 | 每视觉周期 | 单箱在条尾 |
| 宝箱条·稀有度 | `_cycle_chest_rarities` | 种子化加权 | 每视觉周期 | 单箱五档 |
| 老虎机·三同/两同 | `spin_result` / `compute_prizes` | 虚拟带均匀取样 | 完成任务 / 领宝箱 | 额外奖励 |
| 老虎机·点数数量 | `draw_grant_count` / `draw_pair_point_count` | 离散幂律 Zipf α=0.9 | 三同点 5-20 / 两同点 1-10 | 高值更常见、仍有长尾 |

---

## 2. 开奖系统(`src/reward_system.py`)

### 2.1 开奖周期:均匀 6-14 操作

```
span = randint(6, 14)     # 每次开奖后重抽
next_roll_at = total_operations + span
```

以**操作数**计(非秒)。节奏不固定,奖励时刻不可预测。

![周期对比](img/roll_span_uniform.svg)

### 2.2 每 10 分钟重抽全部参数

`reshuffle_roll_params()` 每 `SHUFFLE_INTERVAL_SEC = 600` 秒重抽一次,由两个触发器驱动:开奖点检查 + 主窗 QTimer。重抽范围:

| 参数 | 范围 | 分布 |
|------|------|------|
| `gold_chance` | 0.22 - 0.48 | 截断对数正态(σ=0.55) |
| `diamond_chance` | 0.03 - 0.10 | 截断对数正态 |
| `gold_min/max` | 0.08-0.15 / 1.0-2.0 | 均匀 |
| `diamond_min/max` | 0.01-0.03 / 0.12-0.35 | 均匀 |

截断对数正态:中位数落在区间约 25% 分位,多数抽到偏低值,偶发高值。

![开奖概率](img/roll_chance_lognormal.svg)

### 2.3 掉落判定(伯努利,独立)

```
金币: random() < gold_chance
钻石: random() < diamond_chance     # 与金币独立
```

可同时命中、命中其一或全落空。钻石命中后金额下限 0.1(避免显示取整成 0)。

### 2.4 金额:截断对数正态

```
amount = _right_skewed(min, max)    # σ=0.55,中位数在 25% 分位
```

多数靠近下限,偶发靠近上限。

### 2.5 暴击:8% + 对数正态倍率

```
CRIT_CHANCE = 0.08                  # 命中后才判(每货币独立)
mult = _right_skewed(1.2, 20.0, σ=0.95)
```

暴击倍率严重右偏:多数 1.2-3x,极少数接近 20x——"偶发大奖记忆深"。

![暴击倍率](img/crit_mult_lognormal.svg)

---

## 3. 开箱系统(`src/chest_opening.py`)

详见 [开箱系统概率设计](chest-opening-probabilities.md),要点:

- 字母数量:几何分布 p=0.5,均值 2,0-∞ 右偏
- 字母稀有度:5×5 加权表(宝箱越稀有越高档)
- 货币:50%/20% 命中 + 对数正态(均值按稀有度 2→18,0-∞ 无限尾)

![货币对数正态](img/currency_lognormal.svg)

---

## 4. 视觉宝箱条(`src/ui/roll_bar.py`)

与真实开奖(`maybe_roll`)完全独立:不改金币/钻石概率,也不吃开奖操作数。有 ACTIVE 任务时才推进;暂停或关屏不涨。点击领取后箱子写入 `inventory.chests`,再走开箱解锁。

### 4.1 周期:确定性算法(非随机)

```
span = 258 + ((cycle_id × 7) % 15) × 6     # 258-342 秒(约 4.3-5.7 分钟),步长 6
```

7 与 15 **互质**,所以 15 轮内正好走遍全部 15 种跨度(258, 264, …, 342),均值 300 秒。以运行中任务的 `active_seconds + operations//10` 为单位推进。

![缓动条周期跨度](img/ease_span_distribution.svg)

### 4.2 检查点:终点一箱

每个视觉周期只有一个检查点,固定在条尾:

```
p = 1.0                    # 箱子画在 100%
```

到达时发光,并播 `ease/` 下一曲(仅当当前任务正在计数,即 `will_count_operation()`)。满格后停住,点领取后才用溢出进度进入下一轮。

![缓动条检查点](img/ease_checkpoints.svg)

### 4.3 单箱稀有度:种子化加权

每个视觉周期抽一只箱子的稀有度(沿用旧第 3 箱权重):

| 箱子 | 普通 | 罕见 | 稀有 | 史诗 | 传奇 |
|------|------|------|------|------|------|
| 终点箱 | 22% | 25% | 25% | 18% | 10% |

```
rng = random.Random(f"chest:{span}:{cycle_id}")    # 单箱 randrange 抽取
```

![缓动条单箱稀有度](img/ease_rarity_weights.svg)

### 4.4 与真实开奖的独立性

缓动条周期约 5 分钟,真实开奖 6-14 操作,两者刻意解耦。金币/钻石只由 `maybe_roll` 决定;缓动条只发宝箱(点领取入背包)。

---

## 5. 老虎机奖励系统(`src/ui/slot_machine.py`)

完成任务、领取子任务或领取缓动宝箱时弹出三轴老虎机;结果在构造时一次性生成,任何关闭路径经 `_finalize` 恰好结算一次。

### 5.1 四个符号与真实概率

物理带 22 格(金5 / 钻7 / 点7 / ♪3)只负责滚动画面;真实停轴概率由三条虚拟带(72 / 72 / 73 格)均匀取样决定:

| 符号 | 轴1 | 轴2 | 轴3 | 三同概率 | 两同概率 |
|------|-----|-----|-----|---------|---------|
| 金 | 22 | 16 | 6 | 0.56% | 9.45% |
| 钻 | 6 | 4 | 2 | 0.013% | 0.81% |
| 点 | 20 | 30 | 47 | 7.45% | 33.93% |
| ♪ | 24 | 22 | 18 | 2.51% | 18.40% |

三同合计约 10.5%,两同合计约 62.6%(两同只认任意两轴同号且非三同,仍发微奖)。近失演出只认前两轴同号:第三轴减速、过冲擦线后回弹,不改已定结果。

### 5.2 奖励

| 结果 | 奖励 |
|------|------|
| 三同金 | 基础金币 × U[1.5, 4.0] |
| 三同钻 | 基础钻石 × U[0.3, 1.0] |
| 三同点 | 5～20 点(离散幂律 Zipf α=0.9,均值约 10.76;POST `http://127.0.0.1:8765/grant` 加到 webpage-lock 滑动额度) |
| 三同♪ | 3 张随机歌曲试听券 |
| 两同金 | 基础金币 × 0.2 |
| 两同钻 | 基础钻石 × 0.05 |
| 两同点 | 1～10 点(离散幂律 Zipf α=0.9,均值约 3.62) |
| 两同♪ | 1 张试听券 |

- 基础奖励对应币种为 0 时按 1.0 兜底(宝箱场景也有实奖)。
- 当前点数分布(α=0.9)：三同点 5～20 均值约 10.76（P(5)=12.4%、P(20)=3.5%）；两同点 1～10 均值约 3.62（P(1)=31.0%、P(10)=3.9%）。
- 每转期望:可刷次数约 2.03（三同点 7.45%×10.76 + 两同点 33.93%×3.62）、试听券约 0.26。
- 试听券按每张随机歌曲发放;`SlotPrizes.apply` 入背包,`deliver_slot_prizes` 再把点数 POST 到 TaskLoot 内置的 webpage-lock 桥接(`/grant`,127.0.0.1:8765)。

---

## 6. 持久化与迁移

- 开奖运行参数全部存在 `roll_runtime`(`RollRuntime`),含 `next_roll_at / roll_span / segment_colors / 概率 / 金额范围 / last_shuffle_at`
- `settings` 里的旧字段(`roll_interval / roll_chance / gold_chance …`)仅供**旧存档迁移**:加载时被 `_migrate_roll_runtime` 消费一次,随即被新随机参数替换,不再作为固定概率生效
- 开箱只持久化结果与时间戳(奖励已入账),不存任何 RNG 状态
- 宝箱条状态存 `EaseChestsState`(单槽领取防重;旧存档 3 槽只取最后一格),RNG 本身靠种子确定性再生

## 7. 测试与确定性

| 模式 | 用途 | 实现 |
|------|------|------|
| 全局 `random.seed()` | 开奖系统测试 | `tests/test_reward_system.py` 设 seed,断言跨度/顺序 |
| `rng: random.Random` 注入 | 开箱系统测试 | `generate_open_result(rarity, rng)` 传 seed,验证分布不变量 |
| 种子化 `random.Random(str)` | 宝箱条测试 | 同周期同布局断言 |
| `rng: random.Random` 注入 | 老虎机测试 | `tests/test_slot_machine.py` 注入固定三轴结果与种子,断言概率/奖励/动画状态 |

开箱测试覆盖:几何分布右偏(P(1)>P(2)>P(3+))、单箱字母不重复、货币均值≈设定、中位数<均值(右偏)、无限尾值存在(5000 采样 >5× 均值)。

老虎机测试覆盖:虚拟带三同/两同概率、四符号奖励、点数幂律（三同 5..20 / 两同 1..10）、试听券 3 张及近失/悬念表现。

---

## 8. 设计依据与风险提示（研究参考）

以下资料用于说明可变奖励、近失和保底机制的研究背景；它们多来自赌博或付费战利品箱场景，且以综述/横断面研究为主，**不能直接证明 TaskLoot 某组数值会导致成瘾或留存提升**。

- **随机比率强化**：James, O'Malley & Tunney (2017), *Understanding the psychology of mobile gambling: A behavioural synthesis*, British Journal of Psychology. https://pmc.ncbi.nlm.nih.gov/articles/PMC5516195/  
  赌博行为近似 random ratio / variable ratio 强化程序，可变奖励比连续奖励更难消退。
- **奖励变异与不确定性**：*Engineered highs: Reward variability and frequency as potential prerequisites of behavioural addiction* (2023), Addictive Behaviors, PMID 36701907. https://pubmed.ncbi.nlm.nih.gov/36701907/  
  奖励“何时中”与“中多少”的多样性可能增加行为成瘾潜力，但属于理论综述，非针对本应用的因果实验。
- **近失效应证据混杂**：Barton et al. (2017), *The Effect of Losses Disguised as Wins and Near Misses in Electronic Gaming Machines: A Systematic Review*, Journal of Gambling Studies. https://pmc.ncbi.nlm.nih.gov/articles/PMC5663799/  
  51 项研究中，近失会提高继续玩的动机和生理唤醒，但行为结果并不一致。另有 *The Near-Miss Effect in Slot Machines: A Review and Experimental Analysis Over Half a Century Later*. https://pmc.ncbi.nlm.nih.gov/articles/PMC7214505/ 报告多项实验未能复现近失的强化效果。因此近失适合做表现层氛围，不应伪造结果或当作确定有效的留存手段。
- **战利品箱相关性**：Raneri et al. (2022), *The role of microtransactions in Internet Gaming Disorder and Gambling Disorder: A preregistered systematic review*, Addictive Behaviors Reports. https://pmc.ncbi.nlm.nih.gov/articles/PMC9006671/  
  微交易与问题游戏/赌博障碍存在正相关，战利品箱风险更突出；但研究多为横断面调查，因果方向未定。*Loot boxes, problem gambling and problem video gaming: A systematic review and meta-synthesis* (2021), New Media & Society, DOI `10.1177/14614448211027175` 报告战利品箱与问题赌博约 `r≈0.27` 的相关性。
- **保底与概率披露**：荷兰消费者与市场管理局 ACM 立场文件 *Better protection for players of video games* (2025). https://www.acm.nl/system/files/documents/acm-position-paper-video-games.pdf 指出 pity 系统会因“接近保底”推动继续抽取，建议限制可变奖励系统；*Drafting video game loot box regulation for dummies: a Chinese lesson* (2022), DOI `10.1080/13600834.2022.2088062` 讨论固定/递进式 pity-timer 与概率披露效果有限；*Monetization mechanisms in gacha games* (2025), https://www.sciencedirect.com/science/article/abs/pii/S1875952125001247 的 N=457 实验发现 pity 降低感知风险、提高付费意愿，也可能鼓励非理性消费。

**落地原则**：

- 奖励服务于真实任务完成，不引入真实货币/付费随机奖励；
- 概率与保底规则透明、可预测，不伪造近失结果或隐藏动态概率；
- 如加入保底/连续完成奖励，展示进度并设上限，避免无限抽取；
- TaskLoot 是自律工具，不追求赌场式“最大化无意义操作”，避免奖励机制反噬任务管理目标。
