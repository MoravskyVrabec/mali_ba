// mali_ba_state_core.cc
// Core state implementation (constructor, basic state API functions)

#include "open_spiel/games/mali_ba/mali_ba_common.h"
#include "open_spiel/games/mali_ba/mali_ba_state.h"
#include "open_spiel/games/mali_ba/mali_ba_game.h"
#include "open_spiel/games/mali_ba/mali_ba_observer.h"
#include "open_spiel/games/mali_ba/hex_grid.h"

#include <algorithm>
#include <map>
#include <memory>
#include <sstream>
#include <fstream>
#include <filesystem>

#include "open_spiel/abseil-cpp/absl/strings/str_cat.h"
#include "open_spiel/spiel.h"
#include "open_spiel/spiel_globals.h"
#include "open_spiel/observer.h"
#include "open_spiel/spiel_utils.h"
#include "open_spiel/utils/tensor_view.h" // THIS INCLUDE for DataType

namespace open_spiel
{
    namespace mali_ba
    {
        namespace { // Use anonymous namespace for local constants/helpers
            // Max values needed for plane indexing (match observer)
            constexpr int kMaxPlayersObs = 5;
            constexpr int kNumMeepleColorsObs = 10;

            class VectorTensorAllocator : public Allocator {
            public:
                static int GetSize(const absl::InlinedVector<int, 4>& shape) { // Pass by const ref here is fine
                    if (shape.empty()) return 0;
                    return std::accumulate(shape.begin(), shape.end(), 1, std::multiplies<int>());
                }

                SpanTensor Get(absl::string_view name,
                                const absl::InlinedVector<int, 4>& shape) override {
                    SPIEL_CHECK_EQ(name, "observation");
                    buffer_.resize(GetSize(shape));

                    SpanTensorInfo info(name, shape);

                    return SpanTensor(info, absl::MakeSpan(buffer_));
                }

                const std::vector<float>& GetBuffer() const { return buffer_; }

            private:
                std::vector<float> buffer_;
            };
        } // namespace

        int Mali_BaState::PlayMoveCount() const {
            return std::max(0, (int)history_.size() - GetGame()->NumSetupMoves());
        }

        // Returns true if any player is in a near-win state:
        // 1. Has rare goods from >= rare_region_threshold different regions, OR
        // 2. Has a trading center in Timbuktu AND a trading center in a desert city (Agadez/Oudane), OR
        // 3. Has a trading center in Timbuktu AND a trading center in any coastal city.
        bool Mali_BaState::IsNearWin(int rare_region_threshold) const {
            static const int timbuktu_id = GetCityID("Timbuktu");
            static const int agadez_id   = GetCityID("Agadez");
            static const int oudane_id   = GetCityID("Oudane");

            // Pre-build a map: city location -> city id for fast lookup
            std::map<HexCoord, int> city_loc_to_id;
            for (const auto& city : GetGame()->GetCities()) {
                city_loc_to_id[city.location] = city.id;
            }

            const std::set<HexCoord>& coastal_hexes = GetGame()->GetCoastalHexes();

            // Build set of city IDs on coastal hexes
            std::set<int> coastal_city_ids;
            for (const auto& city : GetGame()->GetCities()) {
                if (coastal_hexes.count(city.location)) {
                    coastal_city_ids.insert(city.id);
                }
            }

            for (Player p = 0; p < NumPlayers(); ++p) {
                // --- Condition 1: rare goods from N regions ---
                std::set<int> regions_covered;
                if (p < (int)rare_goods_.size()) {
                    for (const auto& [good_name, good_count] : rare_goods_[p]) {
                        if (good_count > 0) {
                            for (const auto& city : GetGame()->GetCities()) {
                                if (city.rare_good == good_name) {
                                    int rid = GetGame()->GetRegionForHex(city.location);
                                    if (rid != -1) regions_covered.insert(rid);
                                    break;
                                }
                            }
                        }
                    }
                }
                if ((int)regions_covered.size() >= rare_region_threshold) return true;

                // --- Conditions 2 & 3: center in Timbuktu AND center in desert or coastal city ---
                PlayerColor pc = GetPlayerColor(p);
                bool has_timbuktu_center = false;
                bool has_desert_center   = false;
                bool has_coastal_center  = false;
                for (const auto& [hex, posts] : trade_posts_locations_) {
                    auto it = city_loc_to_id.find(hex);
                    if (it == city_loc_to_id.end()) continue;
                    int cid = it->second;
                    for (const auto& post : posts) {
                        if (post.owner == pc && post.type == TradePostType::kCenter) {
                            if (cid == timbuktu_id) has_timbuktu_center = true;
                            if (cid == agadez_id || cid == oudane_id) has_desert_center = true;
                            if (coastal_city_ids.count(cid)) has_coastal_center = true;
                        }
                    }
                }
                if (has_timbuktu_center && (has_desert_center || has_coastal_center)) return true;
            }
            return false;
        }

        // --- State Constructor ---
        Mali_BaState::Mali_BaState(std::shared_ptr<const Game> game)
            : State(game),
              current_phase_(Phase::kSetup),
              current_player_id_(kChancePlayerId),
              current_player_color_(PlayerColor::kEmpty),
              next_route_id_(1)
        {
            // LOG_INFO("Mali_BaState::Constructor: ENTRY");  // already exists as DEBUG, change to INFO
            rng_.seed(GetGame()->GetRNGSeed());
            // LOG_INFO("Mali_BaState::Constructor: rng seeded");
            
            int num_players = game_->NumPlayers();
            // LOG_INFO("Mali_BaState::Constructor: num_players=", num_players);
            common_goods_.resize(num_players);
            rare_goods_.resize(num_players);
            player_posts_supply_.resize(num_players);
            // Initialize cumulative_returns_
            cumulative_returns_.resize(game_->NumPlayers(), 0.0);

            // LOG_INFO("Mali_BaState::Constructor: vectors resized, calling InitializeBoard");

            InitializeBoard();
            //LOG_INFO("Mali_BaState::Constructor: EXIT");
        }

        // --- State Copy Constructor ---
        Mali_BaState::Mali_BaState(const Mali_BaState& other)
            : State(other),
              current_phase_(other.current_phase_),
              current_player_id_(other.current_player_id_),
              current_player_color_(other.current_player_color_),
              player_token_locations_(other.player_token_locations_),
              player_posts_supply_(other.player_posts_supply_),
              hex_meeples_(other.hex_meeples_),
              trade_posts_locations_(other.trade_posts_locations_),
              common_goods_(other.common_goods_),
              rare_goods_(other.rare_goods_),
              trade_routes_(other.trade_routes_),
              next_route_id_(other.next_route_id_),
              moves_history_(other.moves_history_),
              rng_(other.rng_),
              is_terminal_(other.is_terminal_),
              // undo_stack_ is deliberately NOT copied. Each StateSnapshot holds a full
              // copy of the board maps plus moves_history_, and one is pushed on every
              // DoApplyAction without ever being cleared, so by move 400 the stack holds
              // 400 snapshots. Copying it made Clone() cost grow linearly with game
              // length -- measured 0.24 ms at move 25 rising to 3.09 ms at move 400, a
              // constant ~0.0074 ms per move elapsed, i.e. ~97% of clone cost late in a
              // game was this one member.
              //
              // That matters because MCTS clones the root state once per simulation
              // (mcts.py _apply_tree_policy), which at ~330 sims/move over 420 moves is
              // ~139,000 clones per game -- making this the single largest cost in
              // self-play, well ahead of neural network inference (~1.3 ms, flat).
              //
              // Nothing in the training pipeline undoes moves: UndoAction is referenced
              // only by mali_ba_test.cc, whose call site is commented out, and the Python
              // trainer and bindings never call it. A clone therefore starts with an empty
              // undo stack and cannot be undone -- UndoAction/UndoLastAction remain valid
              // on a state that has had actions applied to it directly (the GUI's state),
              // because that state pushes its own snapshots as normal.
              game_end_triggered_by_player_(other.game_end_triggered_by_player_),
              final_round_end_seat_(other.final_round_end_seat_),
              winning_player_(other.winning_player_),
              game_end_reason_(other.game_end_reason_),
              meeples_in_hand_(other.meeples_in_hand_),
              current_mancala_path_(other.current_mancala_path_),
              current_mancala_hex_(other.current_mancala_hex_),
              last_action_hex_(other.last_action_hex_),
              last_was_income_(other.last_was_income_),   // copied since 2026-12-22 (clones forgot it)
              missing_meeples_(other.missing_meeples_),
              pending_route_declaration_(other.pending_route_declaration_),
              goods_choice_seats_(other.goods_choice_seats_),
              income_block_seats_(other.income_block_seats_),
              pending_upgrade_hex_(other.pending_upgrade_hex_),
              upgrade_common_paid_(other.upgrade_common_paid_),
              pending_income_(other.pending_income_),
              pending_income_choices_(other.pending_income_choices_),
              removal_queue_(other.removal_queue_),
              removal_left_(other.removal_left_),
              removal_pays_(other.removal_pays_),
              removal_hex_(other.removal_hex_),
              removal_then_(other.removal_then_),
              shortfall_units_(other.shortfall_units_),
              shortfall_common_paid_(other.shortfall_common_paid_)
        {
            // Caches are intentionally NOT copied. They will be regenerated on the clone when needed.
            // Copy the cumulative returns
            cumulative_returns_ = other.cumulative_returns_;
        }


        std::unique_ptr<State> Mali_BaState::Clone() const {
            return std::make_unique<Mali_BaState>(*this);
        }

        // --- Delegating Getters ---
        const Mali_BaGame *Mali_BaState::GetGame() const {
          // This performs the cast from the base Game pointer to the derived Mali_BaGame pointer.
          return static_cast<const Mali_BaGame *>(game_.get());
        }
        const std::set<HexCoord>& Mali_BaState::ValidHexes() const {
          return GetGame()->GetValidHexes();
        }
        const std::vector<City>& Mali_BaState::GetCities() const {
          return GetGame()->GetCities();
        }
        int Mali_BaState::GridRadius() const {
          return GetGame()->GetGridRadius();
        }
        bool Mali_BaState::IsValidHex(const HexCoord &hex) const {
          return GetGame()->GetValidHexes().count(hex) > 0;
        }

        TradePostType Mali_BaState::GetPlayerPostType(const HexCoord& hex, PlayerColor color) const {
            for (const auto& post : GetTradePostsAt(hex)) {
                if (post.owner == color) return post.type;
            }
            return TradePostType::kNone;
        }

        bool Mali_BaState::CanTakeIncome() const {
            // Player can take income if they have at least one trade post or center anywhere
            for (const auto& [hex, posts] : trade_posts_locations_) {
                for (const auto& post : posts) {
                    if (post.owner == current_player_color_) return true;
                }
            }
            return false;
        }

        void Mali_BaState::InitializeBoard() {
            const GameRules& rules = GetGame()->GetRules();
            player_token_locations_.clear();
            hex_meeples_.clear();
            trade_posts_locations_.clear();
            for (const auto &hex : GetGame()->GetValidHexes()) {
                hex_meeples_[hex] = {};
                trade_posts_locations_[hex] = {};
            }
            for (int i = 0; i < game_->NumPlayers(); ++i) {
                player_posts_supply_[i] = rules.posts_per_player;
            }
        }

        Player Mali_BaState::CurrentPlayer() const {
            if (is_terminal_) return kTerminalPlayerId;
            return current_player_id_;
        }

        bool Mali_BaState::IsChanceNode() const {
            return current_player_id_ == kChancePlayerId;
        }

        std::vector<std::pair<Action, double>> Mali_BaState::ChanceOutcomes() const {
            SPIEL_CHECK_TRUE(IsChanceNode());
            std::vector<std::pair<Action, double>> outcomes;
            outcomes.reserve(kNumSetupOutcomes);
            const double p = 1.0 / kNumSetupOutcomes;
            for (int i = 0; i < kNumSetupOutcomes; ++i)
                outcomes.emplace_back(kChanceSetupAction + i, p);
            return outcomes;
        }
        
        // =============================================================================
        // ACTION GENERATION & DECODING LOGIC
        // =============================================================================
        // This function is now the source of truth for legal action generation.
        LegalActionsResult Mali_BaState::GetLegalActionsAndCounts() const {
            // LOG_INFO("GetLegalActionsAndCounts: ENTRY, phase=", (int)current_phase_);
            if (cached_legal_actions_result_) return *cached_legal_actions_result_;

            LegalActionsResult result;
            if (IsTerminal()) return result;

            if (IsChanceNode()) {
                result.actions.reserve(kNumSetupOutcomes);
                for (int i = 0; i < kNumSetupOutcomes; ++i)
                    result.actions.push_back(kChanceSetupAction + i);
                cached_legal_actions_result_ = result;
                return result;
            }

            // AI/Heuristic Player Types
            PlayerType current_player_type = GetGame()->GetPlayerTypes()[current_player_id_];

            switch (current_phase_) {
                case Phase::kPlaceToken: {
                    for (int i = 0; i < GetGame()->NumHexes(); ++i) {
                        HexCoord hex = GetGame()->IndexToCoord(i);
                        if (player_token_locations_.find(hex) == player_token_locations_.end() &&
                            GetGame()->GetCityAt(hex) == nullptr) {
                            // CHANGED: Use the new dynamic hex selection base
                            result.actions.push_back(kHexSelectionBase + i); 
                            result.counts.place_token_moves++;
                        }
                    }
                    break;
                }

                case Phase::kPlay: {
                    if (current_player_type == PlayerType::kHuman) {
                        result.actions.push_back(kPassAction);
                    }
                    
                    // 1. Income Action
                    // Taking income twice in a row is blocked only when the ini asks for
                    // it (block_consecutive_income), or for this seat (SetIncomeBlockSeats:
                    // bots in human play): a training aid, not a game rule.
                    bool income_blocked = last_was_income_[current_player_id_] &&
                                          (GetGame()->GetRules().block_consecutive_income ||
                                           IncomeBlockedFor(current_player_id_));
                    if (CanTakeIncome() && !income_blocked) {
                        result.actions.push_back(kIncomeAction);
                        result.counts.income_moves++;
                    }

                    // 2. Mancala Starts
                    for (int i = 0; i < GetGame()->NumHexes(); ++i) {
                        HexCoord hex = GetGame()->IndexToCoord(i);
                        if (HasTokenAt(hex, current_player_color_)) {
                            // total_steps = meeples in hand + 1 for the token landing
                            const int total_steps = static_cast<int>(GetMeeplesAt(hex).size()) + 1;
                            
                            // A fast DFS to check if a valid non-self-intersecting path exists.
                            // This guarantees the agent won't get trapped mid-move.
                            auto has_valid_mancala_path = [&](const HexCoord& start_pos, int steps) {
                                std::vector<HexCoord> path = {start_pos};
                                
                                // Recursive lambda for depth-first search
                                std::function<bool(const HexCoord&, int)> dfs = [&](const HexCoord& current, int depth) -> bool {
                                    if (depth == 0) return true; // Found a complete path!
                                    
                                    for (int d = 0; d < 6; ++d) {
                                        HexCoord next_hex = current + kHexDirections[d];
                                        
                                        // Must be on-board and not already visited in this path
                                        if (IsValidHex(next_hex) && 
                                            std::find(path.begin(), path.end(), next_hex) == path.end()) {
                                            
                                            path.push_back(next_hex);
                                            if (dfs(next_hex, depth - 1)) {
                                                return true;
                                            }
                                            path.pop_back(); // Backtrack
                                        }
                                    }
                                    return false;
                                };
                                
                                return dfs(start_pos, steps);
                            };

                            // Only allow the move if a complete path is physically possible
                            if (has_valid_mancala_path(hex, total_steps)) {
                                result.actions.push_back(kMancalaStartBase + i);
                                result.counts.mancala_moves++;
                            }
                        }
                    }

                    // 3. Upgrades
                    if (HasSufficientResourcesForUpgrade(current_player_id_)) {
                        for (int i = 0; i < GetGame()->NumHexes(); ++i) {
                            HexCoord hex = GetGame()->IndexToCoord(i);
                            if (CanUpgradePostAt(hex, current_player_color_)) {   // incl. the (n-1) centers rule
                                result.actions.push_back(kUpgradeBase + i);
                                result.counts.upgrade_moves++;
                            }
                        }
                    }
                    break;
                }

                case Phase::kMancalaStep:
                case Phase::kMancalaTokenStep: {
                    // How many more steps does the mancala need to complete?
                    // meeples_in_hand_ holds meeples still to place; each step places one.
                    const int steps_needed = static_cast<int>(meeples_in_hand_.size());

                    for (int i = 0; i < 6; ++i) {
                        HexCoord target = current_mancala_hex_ + kHexDirections[i];

                        // Rule 1: Must be on the board
                        if (!IsValidHex(target)) continue;

                        // Rule 2: Cannot revisit a hex in the current path
                        if (std::find(current_mancala_path_.begin(), current_mancala_path_.end(), target)
                            != current_mancala_path_.end()) {
                            continue;
                        }

                        // Rule 3: BFS reachability check — prune directions where there
                        // aren't enough reachable unvisited hexes to complete the mancala.
                        // For meeple steps: need steps_needed reachable hexes (including
                        // one for the token to land after all meeples are placed).
                        // steps_needed - 1 because moving to target counts as one step.
                        // We always check (even steps_needed==1) to ensure the token
                        // has at least one landing hex after the final meeple step.
                        {
                        const int needed_after_target = (current_phase_ == Phase::kMancalaTokenStep)
                            ? 0  // token step: just needs a valid hex to land on (rules 1&2 suffice)
                            : steps_needed; // meeple steps: need room for remaining meeples + token
                            // BFS from target, blocked by current_mancala_path_ and current_mancala_hex_
                            std::vector<HexCoord> blocked = current_mancala_path_;
                            blocked.push_back(current_mancala_hex_);

                            std::vector<HexCoord> frontier = {target};
                            std::vector<HexCoord> visited = {target};
                            int reachable = 0;
                            const int needed = needed_after_target;

                            while (!frontier.empty() && reachable < needed) {
                                std::vector<HexCoord> next_frontier;
                                for (const HexCoord& h : frontier) {
                                    for (int d = 0; d < 6; ++d) {
                                        HexCoord nb = h + kHexDirections[d];
                                        if (!IsValidHex(nb)) continue;
                                        if (std::find(visited.begin(), visited.end(), nb) != visited.end()) continue;
                                        if (std::find(blocked.begin(), blocked.end(), nb) != blocked.end()) continue;
                                        visited.push_back(nb);
                                        next_frontier.push_back(nb);
                                        ++reachable;
                                        if (reachable >= needed) break;
                                    }
                                    if (reachable >= needed) break;
                                }
                                frontier = next_frontier;
                            }

                            if (reachable < needed) continue; // not enough room — prune
                        }

                        result.actions.push_back(kMancalaDirectionBase + i);
                    }
                    // If the token is completely boxed in, allow passing to end the mancala
                    // turn early (remaining meeples drop on current hex, token stays).
                    if (result.actions.empty()) {
                        result.actions.push_back(kPassAction);
                    }
                    break;
                }

                case Phase::kOptionalPost: {
                    result.actions.push_back(kPassAction); // Decline
                    
                    // Can only place post if a meeple is present, or player has resources
                    if (CanPlaceTradingPostAt(last_action_hex_, current_player_color_)) {
                        result.actions.push_back(kPlacePostAction);
                    }
                    break;
                }

                case Phase::kOptionalPostPayment: {
                    // Populate with valid resources the player can spend
                    // (e.g., 0-14 representing the common goods)
                    const auto& common_goods = GetPlayerCommonGoods(current_player_id_);
                    for (const auto& [name, count] : common_goods) {
                        if (count > 0) {
                            int good_id = GoodsManager::GetInstance().GetCommonGoodIndex(name);
                            result.actions.push_back(kPaymentBase + good_id);
                        }
                    }
                    break;
                }

                case Phase::kOptionalRoute: {
                    result.actions.push_back(kPassAction); // Decline / End Turn
                    
                    // Generate valid routes originating from `last_action_hex_`
                    auto possible_routes = FindRouteOptions(current_player_color_, last_action_hex_);
                    for (size_t i = 0; i < std::min(possible_routes.size(), (size_t)300); ++i) {
                        result.actions.push_back(kRouteBase + i);
                        result.counts.trade_route_create_moves++;
                    }
                    break;
                }

                // Pay for an upgrade (seats that choose their own goods): one rare good
                // (kRouteBase + its index in the rare goods list; offered only before any
                // common good is paid), or common goods one at a time (kPaymentBase +
                // index), offered while enough common goods remain to finish paying.
                case Phase::kUpgradePayment: {
                    const GameRules& rules = GetGame()->GetRules();
                    const auto& gm = GoodsManager::GetInstance();
                    if (upgrade_common_paid_ == 0) {
                        for (const auto& [name, count] : GetPlayerRareGoods(current_player_id_)) {
                            int id = gm.GetRareGoodIndex(name);
                            if (count >= rules.upgrade_cost_rare && id >= 0)
                                result.actions.push_back(kRouteBase + id);
                        }
                    }
                    int total_common = 0;
                    for (const auto& [name, count] : GetPlayerCommonGoods(current_player_id_))
                        total_common += std::max(0, count);
                    if (total_common >= rules.upgrade_cost_common - upgrade_common_paid_) {
                        for (const auto& [name, count] : GetPlayerCommonGoods(current_player_id_)) {
                            int id = gm.GetCommonGoodIndex(name);
                            if (count > 0 && id >= 0) result.actions.push_back(kPaymentBase + id);
                        }
                    }
                    std::sort(result.actions.begin(), result.actions.end());
                    break;
                }

                // Traders (seats that choose): the hex of the next meeple to remove.
                case Phase::kMeepleRemoval: {
                    for (const HexCoord& h : RemovalHexes())
                        result.actions.push_back(kHexSelectionBase + GetGame()->CoordToIndex(h));
                    std::sort(result.actions.begin(), result.actions.end());
                    break;
                }

                // Traders (seats that choose): pay for missing meeples, a common good at
                // a time (kPaymentBase + index) or a rare good (kRouteBase + index).
                case Phase::kShortfallPayment: {
                    result.actions = ShortfallActions();
                    break;
                }

                // Pick the goods for the next income source that offers a choice:
                // kRouteBase + the option's index.
                case Phase::kIncomeChoice: {
                    if (!pending_income_choices_.empty()) {
                        const auto& options = pending_income_choices_.front().options;
                        for (size_t i = 0; i < options.size(); ++i)
                            result.actions.push_back(kRouteBase + static_cast<Action>(i));
                    }
                    break;
                }
            }

            cached_legal_actions_result_ = result;

            // // Diagnostic: log when the only legal action is Pass
            // if (result.actions.size() == 1 && result.actions[0] == kPassAction) {
            //     int supply = (current_player_id_ >= 0 && current_player_id_ < (int)player_posts_supply_.size())
            //         ? player_posts_supply_[current_player_id_] : -1;
            //     LOG_INFO("[PASS_ONLY] Player ", current_player_id_,
            //         " has only Pass. phase=", (int)current_phase_,
            //         " posts_supply=", supply,
            //         " income_ok=", CanTakeIncome(),
            //         " upgrade_ok=", HasSufficientResourcesForUpgrade(current_player_id_),
            //         " mancala_hex=", current_mancala_hex_.ToString(),
            //         " path_len=", (int)current_mancala_path_.size());
            // }

            return result;
        }

        std::vector<Action> Mali_BaState::LegalActions() const {
            if (cached_legal_actions_result_) {
                return cached_legal_actions_result_->actions;
            }
            // Temporarily cast away const to populate the cache
            const_cast<Mali_BaState*>(this)->GetLegalActionsAndCounts();
            return cached_legal_actions_result_->actions;
        }

        void Mali_BaState::ApplyPlaceTokenMove(const Move &move) {
            // ... (this function is correct and remains unchanged) ...
             SPIEL_CHECK_EQ(move.type, ActionType::kPlaceToken);
            SPIEL_CHECK_TRUE(IsValidHex(move.start_hex));

            AddTokenAt(move.start_hex, move.player);

            const int required_tokens_per_player = GetGame()->GetTokensPerPlayer();
            const int num_players = game_->NumPlayers();

            std::map<PlayerColor, int> player_token_counts;
            for (const auto& [hex, colors] : player_token_locations_) {
                for (PlayerColor color : colors) {
                    if (color != PlayerColor::kEmpty) {
                        player_token_counts[color]++;
                    }
                }
            }

            bool all_players_placed_tokens = true;
            if (player_token_counts.size() < num_players) {
                all_players_placed_tokens = false;
            } else {
                const auto& player_colors = GetGame()->GetPlayerColors();
                for (const auto& color : player_colors) {
                    int count = 0;
                    auto it = player_token_counts.find(color);
                    if (it != player_token_counts.end()) {
                        count = it->second;
                    }
                    if (count < required_tokens_per_player) {
                        all_players_placed_tokens = false;
                        break;
                    }
                }
            }

            if (all_players_placed_tokens) {
                LOG_INFO("✅ All tokens placed - transitioning to PLAY phase");
                SetCurrentPhase(Phase::kPlay);
                current_player_id_ = MainPlayStartSeat();
                current_player_color_ = GetPlayerColor(current_player_id_);
            }
        }

        // This function now ONLY handles the token and meeple movement.
        void Mali_BaState::ApplyMancalaMove(const Move& move) {
            SPIEL_CHECK_EQ(move.type, ActionType::kMancala);
            SPIEL_CHECK_FALSE(move.path.empty());
            SPIEL_CHECK_TRUE(HasTokenAt(move.start_hex, move.player));

            const std::vector<MeepleColor> meeples_to_distribute = GetMeeplesAt(move.start_hex);
            const int num_meeples = meeples_to_distribute.size();
            const HexCoord& end_hex = move.path[0];
            
            // Pathfinding logic 
            std::vector<HexCoord> actual_path;
            if (num_meeples == 0) {
                SPIEL_CHECK_EQ(move.start_hex.Distance(end_hex), 1);
                actual_path = {end_hex};
            } else {
                actual_path = FindShortestPath(move.start_hex, end_hex, num_meeples);
                if (actual_path.empty()) {
                    LOG_WARN("No valid Mancala path found for ", move.start_hex.ToString(), " -> ", end_hex.ToString(), ". Treating as a pass.");
                    return;
                }
            }

            // State changes for token/meeple movement 
            bool removed = RemoveTokenAt(move.start_hex, move.player);
            SPIEL_CHECK_TRUE(removed);
            hex_meeples_.erase(move.start_hex);
            
            AddTokenAt(end_hex, move.player);

            for (int i = 0; i < num_meeples && i < actual_path.size() - 1; ++i) {
                const HexCoord& dest_hex = actual_path[i];
                hex_meeples_[dest_hex].push_back(meeples_to_distribute[i]);
            }
            
        }

        // This function ONLY handles placing the post and paying for it.
        void Mali_BaState::ApplyPlacePostFromMancala(const Move &move) {
            const HexCoord& end_hex = move.path[0];
            SPIEL_CHECK_TRUE(CanPlaceTradingPostAt(end_hex, move.player));

            AddTradingPost(end_hex, move.player, TradePostType::kPost);
            
            // Payment logic
            auto& meeples_at_dest = hex_meeples_[end_hex];
            if (!meeples_at_dest.empty()) {
                meeples_at_dest.pop_back();
                //LOG_DEBUG("Paid for trading post with a meeple at ", end_hex.ToString());
            } else {
                Player player_id = GetPlayerId(move.player);
                bool paid = false;
                if (player_id != kInvalidPlayer) {
                    for (auto& [name, count] : common_goods_[player_id]) {
                        if (count > 0) { count--; paid = true; break; }
                    }
                    if (!paid) {
                        for (auto& [name, count] : rare_goods_[player_id]) {
                            if (count > 0) { count--; paid = true; break; }
                        }
                    }
                }
                if (!paid) {
                    SpielFatalError("ApplyPlacePostFromMancala: No meeple or resource to pay for post.");
                }
                LOG_DEBUG("Paid for trading post with a resource.");
            }
        }

        void Mali_BaState::ApplyTradingPostUpgrade(const HexCoord& hex) {
            // Check if the player actually has a post to upgrade.
            bool has_player_post = false;
            const auto& posts = GetTradePostsAt(hex);
            for (const auto& post : posts) {
                if (post.owner == current_player_color_ && post.type == TradePostType::kPost) {
                    has_player_post = true;
                    break;
                }
            }
            if (!has_player_post) {
                LOG_WARN("ApplyTradingPostUpgrade ERROR: No trading post to upgrade at ", hex.ToString());
                return;
            }

            Player player_id = GetPlayerId(current_player_color_);
            const GameRules& rules = GetGame()->GetRules();
            const int common_cost = rules.upgrade_cost_common;
            const int rare_cost = rules.upgrade_cost_rare;
            bool paid = false;

            /* Payment Decision Tree:
                Do I have surplus rare goods (count > 1)?
                ├─ YES → Use 1 rare good ✅ DONE
                └─ NO → Do I have enough common goods total (≥ 3)?
                    ├─ YES → Use common goods with variety preservation ✅ DONE  
                    └─ NO → Do I have any rare goods at all?
                        ├─ YES → Use 1 rare good ✅ DONE
                        └─ NO → ❌ Cannot upgrade (should only reach if there's a bug)
            */

            // A. Is there a surplus rare good to pay with?
            std::string rare_good_to_spend = "";
            if (player_id < rare_goods_.size()) {
                for (const auto& [name, count] : rare_goods_[player_id]) {
                    if (count > rare_cost) { // Cost is 1, so count > 1 means surplus.
                        rare_good_to_spend = name;
                        break;
                    }
                }
            }

            if (!rare_good_to_spend.empty()) {
                rare_goods_[player_id][rare_good_to_spend] -= rare_cost;
                paid = true;
                LOG_DEBUG("Paid for upgrade with surplus rare good: ", rare_good_to_spend);
            }

            // B. If not, are there enough common goods to pay with?
            if (!paid) {
                int total_common = 0;
                for (const auto& [name, count] : common_goods_[player_id]) {
                    total_common += count;
                }

                if (total_common >= common_cost) {
                    // Create a vector of goods with their counts for easier manipulation
                    std::vector<std::pair<std::string, int>> goods_list;
                    for (const auto& [name, count] : common_goods_[player_id]) {
                        if (count > 0) {
                            goods_list.push_back({name, count});
                        }
                    }
                    
                    // Sort by count (descending) so we prefer taking from goods with more surplus
                    std::sort(goods_list.begin(), goods_list.end(),
                            [](const auto& a, const auto& b) { return a.second > b.second; });

                    int to_remove = common_cost;
                    std::map<std::string, int> payment_plan; // Track how much to take from each good

                    LOG_DEBUG("Planning payment for upgrade, player: ", player_id, ", cost: ", common_cost);
                    for (const auto& [name, count] : goods_list) {
                        LOG_DEBUG("Available: ", name, " x", count);
                    }

                    // STEP 1: Take surplus goods (anything above 1) from each type
                    for (const auto& [name, count] : goods_list) {
                        if (to_remove == 0) break;
                        
                        int surplus = count - 1; // How much we can take while leaving at least 1
                        if (surplus > 0) {
                            int amount_to_take = std::min(to_remove, surplus);
                            payment_plan[name] += amount_to_take;
                            to_remove -= amount_to_take;
                            LOG_DEBUG("Step 1: Plan to take ", amount_to_take, " ", name, " (surplus)");
                        }
                    }

                    // STEP 2: If we still need more, take goods down to 0, but distribute evenly
                    if (to_remove > 0) {
                        // Count how many different goods we have left to take from
                        int goods_with_remainder = 0;
                        for (const auto& [name, count] : goods_list) {
                            int after_surplus = count - payment_plan[name]; // What's left after taking surplus
                            if (after_surplus > 0) {
                                goods_with_remainder++;
                            }
                        }
                        
                        // Try to distribute the remaining cost evenly across available goods
                        while (to_remove > 0 && goods_with_remainder > 0) {
                            bool took_any_this_round = false;
                            
                            for (const auto& [name, original_count] : goods_list) {
                                if (to_remove == 0) break;
                                
                                int already_taking = payment_plan[name];
                                int remaining_available = original_count - already_taking;
                                
                                if (remaining_available > 0) {
                                    payment_plan[name]++;
                                    to_remove--;
                                    took_any_this_round = true;
                                    LOG_DEBUG("Step 2: Plan to take 1 more ", name, " (total taking: ", payment_plan[name], ")");
                                    
                                    // If we just took the last of this good, decrease the count
                                    if (original_count - payment_plan[name] == 0) {
                                        goods_with_remainder--;
                                    }
                                }
                            }
                            
                            // Safety check to prevent infinite loop
                            if (!took_any_this_round) {
                                LOG_WARN("Payment planning failed - couldn't distribute remaining cost");
                                break;
                            }
                        }
                    }

                    // STEP 3: Execute the payment plan
                    if (to_remove == 0) {
                        for (const auto& [name, amount] : payment_plan) {
                            common_goods_[player_id][name] -= amount;
                            LOG_DEBUG("Paid ", amount, " ", name, " for upgrade (", 
                                    common_goods_[player_id][name], " remaining)");
                        }
                        paid = true;
                        LOG_DEBUG("Successfully paid for upgrade with common goods, preserving variety where possible");
                    } else {
                        LOG_WARN("ApplyTradingPostUpgrade ERROR: Payment planning failed, still need ", to_remove, " more goods");
                    }
                }
            }

            // C. Final fallback: If we couldn't pay with common goods, try any available rare goods
            if (!paid && player_id < rare_goods_.size()) {
                for (auto& [name, count] : rare_goods_[player_id]) {
                    if (count > 0) {
                        count -= rare_cost;
                        paid = true;
                        LOG_DEBUG("Paid for upgrade with non-surplus rare good: ", name, " (fallback option)");
                        break;
                    }
                }
            }
            
            if (!paid) {
                // This should only be reached if HasSufficientResourcesForUpgrade has a bug.
                // It's good to keep the warning for catching future desyncs.
                LOG_WARN("Player: ", current_player_id_, "ApplyTradingPostUpgrade ERROR: Not enough resources to pay with new logic.");
                return;
            }
            
            // If payment was successful, perform the state change.
            UpgradeTradingPost(hex, current_player_color_);
            LOG_DEBUG("Trading post upgraded to center successfully.");
        }

        void Mali_BaState::ApplyIncomeCollection(const std::string& action_str) {
            int total_common =0;
            int total_rare = 0;
            Player player_id = current_player_id_;
            PlayerColor player_color = GetPlayerColor(player_id);
            SPIEL_CHECK_GE(player_id, 0);

            for (const auto& [hex, posts] : trade_posts_locations_) {
                for (const auto& post : posts) {
                    if (post.owner == player_color && post.type == TradePostType::kCenter) {
                        const City* city = GetGame()->GetCityAt(hex);
                        if (city != nullptr) {
                            rare_goods_[player_id][city->rare_good]++;
                            total_rare++;
                        }
                    }
                }
            }

            for (const auto& [hex, posts] : trade_posts_locations_) {
                for (const auto& post : posts) {
                    if (post.owner == player_color && post.type == TradePostType::kCenter) {
                        if (GetGame()->GetCityAt(hex) == nullptr) { 
                            auto connected_cities = GetConnectedCities(hex, player_color);
                            if (!connected_cities.empty()) {
                                const City* chosen_city = connected_cities[0];
                                rare_goods_[player_id][chosen_city->rare_good]++;
                                total_rare++;
                            } else {
                                auto closest_cities = FindClosestCities(hex);
                                if (!closest_cities.empty()) {
                                    common_goods_[player_id][closest_cities[0]->common_good] += 2;
                                    total_common += 2;
                                }
                            }
                        }
                    }
                }
            }

            for (const auto& [hex, posts] : trade_posts_locations_) {
                for (const auto& post : posts) {
                    if (post.owner == player_color && post.type == TradePostType::kPost) {
                        auto closest_cities = FindClosestCities(hex);
                        if (!closest_cities.empty()) {
                            common_goods_[player_id][closest_cities[0]->common_good]++;
                            total_common ++;
                        }
                    }
                }
            }
            LOG_DEBUG("Player ", player_id, " collected income: ", total_common, " common goods, ", total_rare, " rare goods");
        }

        // =====================================================================
        // Goods choices (SetGoodsChoiceSeats): human play only; training never sets it.
        // =====================================================================
        void Mali_BaState::SetGoodsChoiceSeats(const std::vector<int>& seats) {
            goods_choice_seats_.assign(NumPlayers(), false);
            for (int s : seats) {
                if (s >= 0 && s < NumPlayers()) goods_choice_seats_[s] = true;
            }
            ClearCaches();
        }

        std::vector<int> Mali_BaState::GetGoodsChoiceSeats() const {
            std::vector<int> seats;
            for (int s = 0; s < static_cast<int>(goods_choice_seats_.size()); ++s) {
                if (goods_choice_seats_[s]) seats.push_back(s);
            }
            return seats;
        }

        // Income blocks (SetIncomeBlockSeats): bots in human play; training never sets it.
        void Mali_BaState::SetIncomeBlockSeats(const std::vector<int>& seats) {
            income_block_seats_.assign(NumPlayers(), false);
            for (int s : seats) {
                if (s >= 0 && s < NumPlayers()) income_block_seats_[s] = true;
            }
            ClearCaches();
        }

        std::vector<int> Mali_BaState::GetIncomeBlockSeats() const {
            std::vector<int> seats;
            for (int s = 0; s < static_cast<int>(income_block_seats_.size()); ++s) {
                if (income_block_seats_[s]) seats.push_back(s);
            }
            return seats;
        }

        bool Mali_BaState::IncomeBlockedFor(Player player) const {
            return player >= 0 && player < static_cast<Player>(income_block_seats_.size()) &&
                   income_block_seats_[player];
        }

        bool Mali_BaState::ChoosesOwnGoods(Player player) const {
            return player >= 0 && player < static_cast<Player>(goods_choice_seats_.size()) &&
                   goods_choice_seats_[player];
        }

        // More than one way to pay for an upgrade: two kinds of rare good, a rare good or
        // common goods, or common goods in more than one combination. With a single way
        // the engine pays as before (ApplyTradingPostUpgrade), without asking.
        bool Mali_BaState::HasUpgradePaymentChoice(Player player) const {
            const GameRules& rules = GetGame()->GetRules();
            int ways = 0;
            for (const auto& [name, count] : GetPlayerRareGoods(player)) {
                if (count >= rules.upgrade_cost_rare) ways++;
            }
            int total_common = 0, common_kinds = 0;
            for (const auto& [name, count] : GetPlayerCommonGoods(player)) {
                if (count > 0) { total_common += count; common_kinds++; }
            }
            if (total_common >= rules.upgrade_cost_common) {
                ways += (common_kinds == 1 || total_common == rules.upgrade_cost_common) ? 1 : 2;
            }
            return ways > 1;
        }

        // The upgrade is paid for (Phase::kUpgradePayment): the post becomes a center,
        // then the turn goes on exactly as after an engine-paid upgrade.
        void Mali_BaState::FinishUpgrade() {
            UpgradeTradingPost(pending_upgrade_hex_, current_player_color_);
            last_action_hex_ = pending_upgrade_hex_;
            upgrade_common_paid_ = 0;
            AfterUpgrade();
        }

        // =====================================================================
        // Turn flow and meeple removal (meeple_removal = traders, 0.9E01)
        // =====================================================================
        void Mali_BaState::RouteOrEndTurn() {
            if (!HasRouteOptions()) { EndTurn(); } else { current_phase_ = Phase::kOptionalRoute; }
        }

        void Mali_BaState::AfterMancala(bool placed_post) {
            const GameRules& rules = GetGame()->GetRules();
            if (!rules.traders_removal) { RouteOrEndTurn(); return; }
            std::vector<RemovalSegment> segments = {
                {rules.traders_remove_mancala_end, rules.traders_shortfall_mancala}};
            if (placed_post) segments.push_back({rules.traders_remove_post, rules.traders_shortfall_post});
            StartRemoval(last_action_hex_, segments, /*then=*/1);
        }

        void Mali_BaState::AfterUpgrade() {
            const GameRules& rules = GetGame()->GetRules();
            if (!rules.traders_removal) { RouteOrEndTurn(); return; }
            StartRemoval(last_action_hex_,
                         {{rules.traders_remove_upgrade, rules.traders_shortfall_upgrade}}, /*then=*/1);
        }

        void Mali_BaState::AfterRoute(int route_length) {
            const GameRules& rules = GetGame()->GetRules();
            StartRemoval(last_action_hex_,
                         {{RouteRemovalCost(route_length), rules.traders_shortfall_route}}, /*then=*/2);
        }

        // traders_remove_route lists the cost from the shortest route up; each length
        // past the list costs one more than the last entry.
        int Mali_BaState::RouteRemovalCost(int route_length) const {
            const GameRules& rules = GetGame()->GetRules();
            const auto& costs = rules.traders_remove_route;
            const int i = std::max(0, route_length - rules.min_hexes_for_trade_route);
            if (i < static_cast<int>(costs.size())) return costs[i];
            return costs.back() + (i - static_cast<int>(costs.size()) + 1);
        }

        void Mali_BaState::StartRemoval(const HexCoord& hex, const std::vector<RemovalSegment>& segments,
                                        int then) {
            removal_hex_ = hex;
            removal_queue_ = segments;
            removal_left_ = 0;
            removal_pays_ = false;
            removal_then_ = then;
            shortfall_units_ = 0;
            shortfall_common_paid_ = 0;
            ContinueRemoval();
        }

        std::vector<HexCoord> Mali_BaState::RemovalHexes() const {
            std::vector<HexCoord> out;
            if (!GetMeeplesAt(removal_hex_).empty()) out.push_back(removal_hex_);
            for (int d = 0; d < 6; ++d) {
                const HexCoord h = removal_hex_ + kHexDirections[d];
                if (IsValidHex(h) && !GetMeeplesAt(h).empty()) out.push_back(h);
            }
            return out;
        }

        // The fixed rule: the hex with the most meeples; on a tie one without the
        // player's own token, then the first in RemovalHexes order (the current hex,
        // then the six directions).
        HexCoord Mali_BaState::BotRemovalHex() const {
            const auto hexes = RemovalHexes();
            HexCoord best = hexes.front();
            int best_n = -1;
            bool best_own = true;
            for (const HexCoord& h : hexes) {
                const int n = static_cast<int>(GetMeeplesAt(h).size());
                const bool own = HasTokenAt(h, current_player_color_);
                if (n > best_n || (n == best_n && best_own && !own)) {
                    best = h; best_n = n; best_own = own;
                }
            }
            return best;
        }

        // Runs the removal until a seat must choose (kMeepleRemoval, kShortfallPayment)
        // or it is done, then goes on with the turn (removal_then_).
        void Mali_BaState::ContinueRemoval() {
            const GameRules& rules = GetGame()->GetRules();
            const bool chooses = ChoosesOwnGoods(current_player_id_);
            while (true) {
                if (shortfall_units_ > 0) {
                    int commons = 0;
                    for (const auto& [name, count] : GetPlayerCommonGoods(current_player_id_))
                        commons += std::max(0, count);
                    const auto& rares = GetPlayerRareGoods(current_player_id_);
                    if (!ShortfallFeasible(shortfall_units_, shortfall_common_paid_, commons, rares)) {
                        // Too few goods: all the goods that can pay are turned in.
                        if (rules.traders_shortfall_common > 0)
                            for (auto& [name, count] : common_goods_[current_player_id_]) count = 0;
                        if (rules.traders_shortfall_rare > 0)
                            for (auto& [name, count] : rare_goods_[current_player_id_]) count = 0;
                        shortfall_units_ = 0;
                        shortfall_common_paid_ = 0;
                        continue;
                    }
                    const auto actions = ShortfallActions();
                    if (actions.empty()) {          // cannot happen when feasible; never loop
                        shortfall_units_ = 0;
                        shortfall_common_paid_ = 0;
                        continue;
                    }
                    if (actions.size() > 1 && chooses) {
                        current_phase_ = Phase::kShortfallPayment;
                        return;
                    }
                    PayShortfall(actions.size() == 1 ? actions[0] : BotShortfallAction(actions));
                    continue;
                }
                if (removal_left_ > 0) {
                    const auto hexes = RemovalHexes();
                    int available = 0;
                    for (const HexCoord& h : hexes) available += static_cast<int>(GetMeeplesAt(h).size());
                    if (available <= removal_left_) {
                        // Too few (or just enough): all of them go; the rest may cost goods
                        // or points.
                        for (const HexCoord& h : hexes) hex_meeples_[h].clear();
                        const int missing = removal_left_ - available;
                        removal_left_ = 0;
                        if (removal_pays_ && missing > 0 && rules.traders_shortfall_points > 0) {
                            missing_meeples_[current_player_id_] += missing;   // costs points
                            continue;
                        }
                        const bool can_pay = rules.traders_shortfall_common > 0 || rules.traders_shortfall_rare > 0;
                        if (removal_pays_ && missing > 0 && can_pay) {
                            shortfall_units_ = missing;
                            shortfall_common_paid_ = 0;
                        }
                        continue;
                    }
                    if (hexes.size() > 1 && chooses) {
                        current_phase_ = Phase::kMeepleRemoval;
                        return;
                    }
                    RemoveMeepleAt(hexes.size() == 1 ? hexes[0] : BotRemovalHex(), 0);
                    removal_left_--;
                    continue;
                }
                if (!removal_queue_.empty()) {
                    removal_left_ = std::max(0, removal_queue_.front().count);
                    removal_pays_ = removal_queue_.front().pays;
                    removal_queue_.erase(removal_queue_.begin());
                    continue;
                }
                const int then = removal_then_;
                removal_then_ = 0;
                if (then == 1) RouteOrEndTurn(); else EndTurn();
                return;
            }
        }

        // Can `units` missing meeples still be paid for, with `partial` common goods
        // already paid toward the first? Each costs traders_shortfall_common common
        // goods (any mix) or traders_shortfall_rare of one rare good.
        bool Mali_BaState::ShortfallFeasible(int units, int partial, int commons,
                                             const std::map<std::string, int>& rares) const {
            const GameRules& rules = GetGame()->GetRules();
            const int cc = rules.traders_shortfall_common, rr = rules.traders_shortfall_rare;
            if (units <= 0) return true;
            int rare_units = 0;
            if (rr > 0) for (const auto& [name, count] : rares) rare_units += std::max(0, count) / rr;
            if (partial > 0) {
                if (cc <= 0 || commons < cc - partial) return false;
                commons -= cc - partial;
                units -= 1;
            }
            const int common_units = cc > 0 ? commons / cc : 0;
            return rare_units + common_units >= units;
        }

        std::vector<Action> Mali_BaState::ShortfallActions() const {
            const GameRules& rules = GetGame()->GetRules();
            const auto& gm = GoodsManager::GetInstance();
            const int cc = rules.traders_shortfall_common, rr = rules.traders_shortfall_rare;
            const auto& rares = GetPlayerRareGoods(current_player_id_);
            int commons = 0;
            for (const auto& [name, count] : GetPlayerCommonGoods(current_player_id_)) commons += std::max(0, count);
            std::vector<Action> actions;
            if (rr > 0 && shortfall_common_paid_ == 0) {
                for (const auto& [name, count] : rares) {
                    const int id = gm.GetRareGoodIndex(name);
                    if (count < rr || id < 0) continue;
                    std::map<std::string, int> after = rares;
                    after[name] -= rr;
                    if (ShortfallFeasible(shortfall_units_ - 1, 0, commons, after))
                        actions.push_back(kRouteBase + id);
                }
            }
            if (cc > 0) {
                const bool completes = shortfall_common_paid_ + 1 >= cc;
                const bool ok = completes
                    ? ShortfallFeasible(shortfall_units_ - 1, 0, commons - 1, rares)
                    : ShortfallFeasible(shortfall_units_, shortfall_common_paid_ + 1, commons - 1, rares);
                if (ok) {
                    for (const auto& [name, count] : GetPlayerCommonGoods(current_player_id_)) {
                        const int id = gm.GetCommonGoodIndex(name);
                        if (count > 0 && id >= 0) actions.push_back(kPaymentBase + id);
                    }
                }
            }
            std::sort(actions.begin(), actions.end());
            return actions;
        }

        // The fixed rule, like the engine's upgrade payment: a rare good the player has
        // more than one of, else the common good they hold most of, else a rare good.
        Action Mali_BaState::BotShortfallAction(const std::vector<Action>& actions) const {
            const auto& gm = GoodsManager::GetInstance();
            Action best_rare_surplus = kInvalidAction, best_common = kInvalidAction, any_rare = kInvalidAction;
            int best_common_n = 0;
            for (Action a : actions) {
                if (a >= kRouteBase) {
                    const int n = GetRareGoodCount(current_player_id_, gm.GetRareGoodsList()[a - kRouteBase]);
                    if (n > 1 && best_rare_surplus == kInvalidAction) best_rare_surplus = a;
                    if (any_rare == kInvalidAction) any_rare = a;
                } else {
                    const int n = GetCommonGoodCount(current_player_id_, gm.GetCommonGoodsList()[a - kPaymentBase]);
                    if (n > best_common_n) { best_common_n = n; best_common = a; }
                }
            }
            if (best_rare_surplus != kInvalidAction && shortfall_common_paid_ == 0) return best_rare_surplus;
            if (best_common != kInvalidAction) return best_common;
            return any_rare != kInvalidAction ? any_rare : actions.front();
        }

        void Mali_BaState::PayShortfall(Action action) {
            const GameRules& rules = GetGame()->GetRules();
            const auto& gm = GoodsManager::GetInstance();
            if (action >= kRouteBase) {
                rare_goods_[current_player_id_][gm.GetRareGoodsList()[action - kRouteBase]] -=
                    rules.traders_shortfall_rare;
                shortfall_units_--;
                shortfall_common_paid_ = 0;
            } else {
                common_goods_[current_player_id_][gm.GetCommonGoodsList()[action - kPaymentBase]] -= 1;
                if (++shortfall_common_paid_ >= rules.traders_shortfall_common) {
                    shortfall_units_--;
                    shortfall_common_paid_ = 0;
                }
            }
        }

        // Income as the rules give it, for a seat that chooses its own goods. Sources with
        // a single outcome go straight into pending_income_; each source with several
        // becomes a PendingIncomeChoice, decided in Phase::kIncomeChoice in board order:
        //   - a center in a city: that city's rare good;
        //   - a center on a trade route: one rare good of a connected city, or two of
        //     their common goods in any combination (ApplyIncomeCollection always takes
        //     the first connected city's rare good);
        //   - a center on no route: two common goods of the nearest city, any mix when
        //     several are equally near (ApplyIncomeCollection takes the first);
        //   - a post: one common good of the nearest city, a choice on a tie.
        void Mali_BaState::BuildIncomeChoices() {
            pending_income_ = IncomeOutcome();
            pending_income_choices_.clear();
            const PlayerColor color = GetPlayerColor(current_player_id_);

            auto distinct_commons = [](const std::vector<const City*>& cities) {
                std::vector<std::string> goods;
                for (const City* c : cities) {
                    if (std::find(goods.begin(), goods.end(), c->common_good) == goods.end())
                        goods.push_back(c->common_good);
                }
                return goods;
            };
            auto two_commons = [&distinct_commons](const std::vector<const City*>& cities) {
                std::vector<IncomeOutcome> options;
                const auto goods = distinct_commons(cities);
                for (size_t a = 0; a < goods.size(); ++a) {
                    for (size_t b = a; b < goods.size(); ++b) {
                        IncomeOutcome o;
                        o.common[goods[a]] += 1;
                        o.common[goods[b]] += 1;
                        options.push_back(o);
                    }
                }
                return options;
            };
            auto add = [this](const HexCoord& hex, bool is_post, std::vector<IncomeOutcome> options) {
                if (options.empty()) return;
                if (options.size() == 1) {
                    for (const auto& [g, n] : options[0].common) pending_income_.common[g] += n;
                    for (const auto& [g, n] : options[0].rare) pending_income_.rare[g] += n;
                    return;
                }
                PendingIncomeChoice choice;
                choice.hex = hex;
                choice.is_post = is_post;
                choice.options = std::move(options);
                pending_income_choices_.push_back(std::move(choice));
            };

            for (const auto& [hex, posts] : trade_posts_locations_) {
                for (const auto& post : posts) {
                    if (post.owner != color) continue;
                    const City* city = GetGame()->GetCityAt(hex);
                    if (post.type == TradePostType::kCenter && city != nullptr) {
                        IncomeOutcome o;
                        o.rare[city->rare_good] = 1;
                        add(hex, false, {o});
                    } else if (post.type == TradePostType::kCenter) {
                        const auto connected = GetConnectedCities(hex, color);
                        if (!connected.empty()) {
                            std::vector<IncomeOutcome> options;
                            for (const City* c : connected) {
                                IncomeOutcome o;
                                o.rare[c->rare_good] = 1;
                                options.push_back(o);
                            }
                            for (const auto& o : two_commons(connected)) options.push_back(o);
                            add(hex, false, std::move(options));
                        } else {
                            add(hex, false, two_commons(FindClosestCities(hex)));
                        }
                    } else if (post.type == TradePostType::kPost) {
                        std::vector<IncomeOutcome> options;
                        for (const auto& good : distinct_commons(FindClosestCities(hex))) {
                            IncomeOutcome o;
                            o.common[good] = 1;
                            options.push_back(o);
                        }
                        add(hex, true, std::move(options));
                    }
                }
            }
        }

        void Mali_BaState::ApplyIncomeOutcome(const IncomeOutcome& outcome) {
            for (const auto& [good, n] : outcome.common) common_goods_[current_player_id_][good] += n;
            for (const auto& [good, n] : outcome.rare) rare_goods_[current_player_id_][good] += n;
        }

        // "rare=Kora" or "common=Millet,Brass jewelry" (a good twice is listed twice).
        std::string Mali_BaState::IncomeOutcomeToString(const IncomeOutcome& outcome) const {
            auto names = [](const std::map<std::string, int>& goods) {
                std::string out;
                for (const auto& [good, n] : goods) {
                    for (int k = 0; k < n; ++k) out += (out.empty() ? "" : ",") + good;
                }
                return out;
            };
            std::string out;
            if (!outcome.rare.empty()) out += "rare=" + names(outcome.rare);
            if (!outcome.common.empty()) out += (out.empty() ? "" : ";") + std::string("common=") + names(outcome.common);
            return out;
        }

        void Mali_BaState::ApplyTradeRouteCreate(const Move& move) {
            if (move.type != ActionType::kTradeRouteCreate) {
                LOG_WARN("ApplyTradeRouteCreate called with wrong move type");
                return;
            }
            
            for (const auto& hex : move.path) {
                bool has_center = false;
                const auto& posts = GetTradePostsAt(hex);
                for (const auto& post : posts) {
                    if (post.owner == move.player && post.type == TradePostType::kCenter) {
                        has_center = true;
                        break;
                    }
                }
                if (!has_center) {
                    LOG_WARN("ApplyTradeRouteCreate: Player ", static_cast<int>(move.player), 
                            " doesn't have a center at ", hex.ToString());
                    return;
                }
            }
            
            bool success = CreateTradeRoute(move.path, move.player);
            if (success) {
                LOG_DEBUG("Trade route created successfully with ", move.path.size(), " hexes");
            } else {
                LOG_WARN("Failed to create trade route");
            }
        }        

        void Mali_BaState::ApplyTradeRouteDelete(const Move& move) {
            if (move.type != ActionType::kTradeRouteDelete) {
                SpielFatalError("ApplyTradeRouteDelete called with incorrect move type.");
            }
            bool success = DeleteTradeRoute(move.route_id);
            if (!success) {
                LOG_WARN("ApplyTradeRouteDelete: Failed to delete route ", move.route_id);
            }
        }
        
        void Mali_BaState::DoApplyAction(Action action) {
            PushStateToUndoStack();
            is_terminal_ = false;

            if (IsChanceNode()) {
                const int setup_index = static_cast<int>(action - kChanceSetupAction);
                ApplyChanceSetup(setup_index);
                // Vary the state's own generator per layout too, so heuristic
                // tie-breaking is not the identical sequence in every game an
                // actor plays from one game object.
                rng_.seed(static_cast<std::mt19937::result_type>(
                    GetGame()->GetRNGSeed() ^
                    (0x9E3779B97F4A7C15ULL * static_cast<uint64_t>(setup_index + 1))));
                SetCurrentPhase(Phase::kPlaceToken);
                current_player_id_ = 0;
                current_player_color_ = GetPlayerColor(current_player_id_);

                ClearCaches();
                RefreshTerminalStatus();
                return;
            }

            switch (current_phase_) {
                case Phase::kPlaceToken: {
                    int hex_index = action - kHexSelectionBase;
                    HexCoord hex = GetGame()->IndexToCoord(hex_index);
                    
                    AddTokenAt(hex, current_player_color_);

                    // Check if all players have placed their required tokens
                    int required_tokens = GetGame()->GetTokensPerPlayer();
                    bool all_placed = true;
                    
                    for (Player p = 0; p < game_->NumPlayers(); ++p) {
                        PlayerColor c = GetPlayerColor(p);
                        int count = 0;
                        for (const auto& [h, colors] : player_token_locations_) {
                            for (PlayerColor pc : colors) {
                                if (pc == c) count++;
                            }
                        }
                        if (count < required_tokens) {
                            all_placed = false;
                            break;
                        }
                    }

                    if (all_placed) {
                        current_phase_ = Phase::kPlay;
                        current_player_id_ = MainPlayStartSeat();
                        current_player_color_ = GetPlayerColor(current_player_id_);
                    } else if (GetGame()->GetRules().serpentine_token_placement) {
                        // Serpentine: rounds alternate direction, 0,1,2 then 2,1,0 ...
                        // The next placement's index is the number of tokens down so far.
                        int placed = 0;
                        for (const auto& [h, colors] : player_token_locations_) {
                            for (PlayerColor pc : colors) {
                                if (pc != PlayerColor::kEmpty) placed++;
                            }
                        }
                        const int n = game_->NumPlayers();
                        const int pos = placed % n;
                        current_player_id_ = ((placed / n) % 2 == 0) ? pos : n - 1 - pos;
                        current_player_color_ = GetPlayerColor(current_player_id_);
                    } else {
                        // Advance to next player
                        current_player_color_ = GetNextPlayerColor(current_player_color_);
                        current_player_id_ = GetPlayerId(current_player_color_);
                    }
                    break;
                }

                case Phase::kPlay: {
                    // Track consecutive income for training heuristic (not an actual game rule).
                    last_was_income_[current_player_id_] = (action == kIncomeAction);
                    if (action == kIncomeAction) {
                        if (ChoosesOwnGoods(current_player_id_)) {
                            // The fixed part is held back until every choice is made, so
                            // the goods (and the win checks on them) change only once.
                            BuildIncomeChoices();
                            if (!pending_income_choices_.empty()) {
                                current_phase_ = Phase::kIncomeChoice;
                                break;
                            }
                            ApplyIncomeOutcome(pending_income_);
                            pending_income_ = IncomeOutcome();
                        } else {
                            ApplyIncomeCollection("income");
                        }
                        // End Turn
                        current_player_color_ = GetNextPlayerColor(current_player_color_);
                        current_player_id_ = GetPlayerId(current_player_color_);
                    }
                    else if (action >= kUpgradeBase && action < kPaymentBase) {
                        int hex_index = action - kUpgradeBase;
                        last_action_hex_ = GetGame()->IndexToCoord(hex_index);

                        if (ChoosesOwnGoods(current_player_id_) &&
                            HasUpgradePaymentChoice(current_player_id_)) {
                            pending_upgrade_hex_ = last_action_hex_;
                            upgrade_common_paid_ = 0;
                            current_phase_ = Phase::kUpgradePayment;
                            break;
                        }
                        ApplyTradingPostUpgrade(last_action_hex_);
                        AfterUpgrade();
                    }
                    else if (action >= kMancalaStartBase && action < kUpgradeBase) {
                        int hex_index = action - kMancalaStartBase;
                        current_mancala_hex_ = GetGame()->IndexToCoord(hex_index);
                        current_mancala_path_.clear();
                        current_mancala_path_.push_back(current_mancala_hex_);
                        
                        RemoveTokenAt(current_mancala_hex_, current_player_color_);
                        meeples_in_hand_ = GetMeeplesAt(current_mancala_hex_);
                        hex_meeples_[current_mancala_hex_].clear();
                        
                        if (meeples_in_hand_.empty()) {
                            current_phase_ = Phase::kMancalaTokenStep;
                        } else {
                            current_phase_ = Phase::kMancalaStep;
                        }
                    }
                    else if (action == kPassAction) {
                        // End Turn
                        current_player_color_ = GetNextPlayerColor(current_player_color_);
                        current_player_id_ = GetPlayerId(current_player_color_);
                    }
                    break;
                }

                case Phase::kMancalaStep: {
                    if (action == kPassAction) {
                        // Token is boxed in: drop all remaining meeples on current hex.
                        for (MeepleColor m : meeples_in_hand_) {
                            hex_meeples_[current_mancala_hex_].push_back(m);
                        }
                        meeples_in_hand_.clear();
                        last_action_hex_ = current_mancala_hex_;
                        if (!CanPlaceTradingPostAt(last_action_hex_, current_player_color_)) {
                            AfterMancala(false);
                        } else {
                            current_phase_ = Phase::kOptionalPost;
                        }
                        break;
                    }
                    int dir = action - kMancalaDirectionBase;
                    current_mancala_hex_ = current_mancala_hex_ + kHexDirections[dir];
                    current_mancala_path_.push_back(current_mancala_hex_);

                    MeepleColor dropped = meeples_in_hand_.back();
                    meeples_in_hand_.pop_back();
                    hex_meeples_[current_mancala_hex_].push_back(dropped);

                    if (meeples_in_hand_.empty()) {
                        current_phase_ = Phase::kMancalaTokenStep;
                    }
                    break;
                }

                case Phase::kMancalaTokenStep: {
                    if (action == kPassAction) {
                        // Token is boxed in: stay on current hex.
                        last_action_hex_ = current_mancala_hex_;
                        if (!CanPlaceTradingPostAt(last_action_hex_, current_player_color_)) {
                            AfterMancala(false);
                        } else {
                            current_phase_ = Phase::kOptionalPost;
                        }
                        break;
                    }
                    int dir = action - kMancalaDirectionBase;
                    current_mancala_hex_ = current_mancala_hex_ + kHexDirections[dir];
                    current_mancala_path_.push_back(current_mancala_hex_);

                    AddTokenAt(current_mancala_hex_, current_player_color_);
                    last_action_hex_ = current_mancala_hex_;

                    if (!CanPlaceTradingPostAt(last_action_hex_, current_player_color_)) {
                        AfterMancala(false);
                    } else {
                        current_phase_ = Phase::kOptionalPost;
                    }
                    break;
                }

                case Phase::kOptionalPost: {
                    if (action == kPassAction) {
                        AfterMancala(false);
                    } else if (action == kPlacePostAction && GetGame()->GetRules().traders_removal) {
                        // Traders: a post costs no meeple or good here; the removal follows.
                        AddTradingPost(last_action_hex_, current_player_color_, TradePostType::kPost);
                        AfterMancala(true);
                    } else if (action == kPlacePostAction) {
                        if (!GetMeeplesAt(last_action_hex_).empty()) {
                            RemoveMeepleAt(last_action_hex_, 0);
                            AddTradingPost(last_action_hex_, current_player_color_, TradePostType::kPost);
                            if (!HasRouteOptions()) { EndTurn(); } else { current_phase_ = Phase::kOptionalRoute; }
                        } else {
                            current_phase_ = Phase::kOptionalPostPayment;
                        }
                    }
                    break;
                }

                case Phase::kOptionalPostPayment: {
                    int good_id = action - kPaymentBase;
                    std::string good_name = GoodsManager::GetInstance().GetCommonGoodsList()[good_id];
                    
                    common_goods_[current_player_id_][good_name]--;
                    AddTradingPost(last_action_hex_, current_player_color_, TradePostType::kPost);
                    
                    {
                        if (!HasRouteOptions()) { EndTurn(); } else { current_phase_ = Phase::kOptionalRoute; }
                    }
                    break;
                }

                case Phase::kOptionalRoute: {
                    if (action != kPassAction) {
                        int route_id = action - kRouteBase;
                        auto possible_routes = FindRouteOptions(current_player_color_, last_action_hex_);

                        // Safety check in case heuristic route building mismatches
                        if (route_id < possible_routes.size()) {
                            const int length = static_cast<int>(possible_routes[route_id].hexes.size());
                            const bool declared =
                                DeclareRouteOption(possible_routes[route_id], current_player_color_);
                            if (declared && GetGame()->GetRules().traders_removal) {
                                AfterRoute(length);     // removes the route's meeples, then ends the turn
                                break;
                            }
                        }
                    }
                    
                    // End Turn
                    current_player_color_ = GetNextPlayerColor(current_player_color_);
                    current_player_id_ = GetPlayerId(current_player_color_);
                    current_phase_ = Phase::kPlay;
                    meeples_in_hand_.clear();
                    current_mancala_path_.clear();
                    break;
                }

                case Phase::kUpgradePayment: {
                    const GameRules& rules = GetGame()->GetRules();
                    const auto& gm = GoodsManager::GetInstance();
                    bool paid_in_full = false;
                    if (action >= kRouteBase) {
                        const std::string& good = gm.GetRareGoodsList()[action - kRouteBase];
                        rare_goods_[current_player_id_][good] -= rules.upgrade_cost_rare;
                        paid_in_full = true;
                    } else {
                        const std::string& good = gm.GetCommonGoodsList()[action - kPaymentBase];
                        common_goods_[current_player_id_][good] -= 1;
                        paid_in_full = ++upgrade_common_paid_ >= rules.upgrade_cost_common;
                    }
                    if (paid_in_full) FinishUpgrade();
                    break;
                }

                case Phase::kMeepleRemoval: {
                    const HexCoord hex = GetGame()->IndexToCoord(static_cast<int>(action - kHexSelectionBase));
                    RemoveMeepleAt(hex, 0);
                    removal_left_--;
                    ContinueRemoval();
                    break;
                }

                case Phase::kShortfallPayment: {
                    PayShortfall(action);
                    ContinueRemoval();
                    break;
                }

                case Phase::kIncomeChoice: {
                    const IncomeOutcome& chosen =
                        pending_income_choices_.front().options[action - kRouteBase];
                    for (const auto& [good, n] : chosen.common) pending_income_.common[good] += n;
                    for (const auto& [good, n] : chosen.rare) pending_income_.rare[good] += n;
                    pending_income_choices_.erase(pending_income_choices_.begin());
                    if (pending_income_choices_.empty()) {
                        ApplyIncomeOutcome(pending_income_);
                        pending_income_ = IncomeOutcome();
                        current_player_color_ = GetNextPlayerColor(current_player_color_);
                        current_player_id_ = GetPlayerId(current_player_color_);
                        current_phase_ = Phase::kPlay;
                    }
                    break;
                }
                default:
                    break;
            }

            // Recalculate game-end conditions if necessary
            ClearCaches();
            RefreshTerminalStatus();
            // LogHeuristicEndGameDiagnostic(); // disabled during MCTS (fires on every simulation rollout)
        }

        // Simple helper to cleanly hand over the turn and reset mid-turn variables
        void Mali_BaState::EndTurn() {
            current_player_color_ = GetNextPlayerColor(current_player_color_);
            current_player_id_ = GetPlayerId(current_player_color_);
            current_phase_ = Phase::kPlay;
            
            meeples_in_hand_.clear();
            current_mancala_path_.clear();
        }

        std::string Mali_BaState::ActionToString(Player player, Action action) const {
            if (player == kChancePlayerId && action >= kChanceSetupAction &&
                action < kChanceSetupAction + kNumSetupOutcomes)
                return absl::StrCat("Setup_", action - kChanceSetupAction);
            if (action == kPassAction) return "Pass";
            if (action == kIncomeAction) return "TakeIncome";
            if (action == kPlacePostAction) return "PlacePost";

            if (action >= kMancalaDirectionBase && action < kMancalaStartBase) {
                return absl::StrCat("MancalaDir_", action - kMancalaDirectionBase);
            }
            if (action >= kMancalaStartBase && action < kHexSelectionBase) {
                int hex_index = action - kMancalaStartBase;
                if (hex_index >= 0 && hex_index < GetGame()->NumHexes()) {
                    return absl::StrCat("StartMancala_", GetGame()->IndexToCoord(hex_index).ToString());
                }
            }
            if (action >= kHexSelectionBase && action < kUpgradeBase) {
                int hex_index = action - kHexSelectionBase;
                if (hex_index >= 0 && hex_index < GetGame()->NumHexes()) {
                    return absl::StrCat(current_phase_ == Phase::kMeepleRemoval ? "RemoveMeeple_" : "PlaceToken_",
                                        GetGame()->IndexToCoord(hex_index).ToString());
                }
            }
            if (action >= kUpgradeBase && action < kPaymentBase) {
                int hex_index = action - kUpgradeBase;
                if (hex_index >= 0 && hex_index < GetGame()->NumHexes()) {
                    return absl::StrCat("UpgradePost_", GetGame()->IndexToCoord(hex_index).ToString());
                }
            }
            if (action >= kPaymentBase && action < kRouteBase) {
                return absl::StrCat("PayGood_", action - kPaymentBase);
            }
            // In the goods-choice phases the route range means something else.
            if (action >= kRouteBase && (current_phase_ == Phase::kUpgradePayment ||
                                         current_phase_ == Phase::kShortfallPayment)) {
                return absl::StrCat("PayRare_", action - kRouteBase);
            }
            if (action >= kRouteBase && current_phase_ == Phase::kIncomeChoice) {
                // IncomeChoice_center_(x,y,z)_rare=Kora  /  IncomeChoice_post_(x,y,z)_common=Millet
                const size_t i = static_cast<size_t>(action - kRouteBase);
                if (!pending_income_choices_.empty() &&
                    i < pending_income_choices_.front().options.size()) {
                    const auto& c = pending_income_choices_.front();
                    return absl::StrCat("IncomeChoice_", c.is_post ? "post_" : "center_",
                                        c.hex.ToString(), "_", IncomeOutcomeToString(c.options[i]));
                }
                return absl::StrCat("IncomeChoice_", i);
            }
            if (action >= kRouteBase) {
                return absl::StrCat("DeclareRoute_", action - kRouteBase);
            }

            return absl::StrCat("UnknownAction_", action);
        }
        
        void Mali_BaState::PushStateToUndoStack() {
            undo_stack_.emplace_back(StateSnapshot{
                current_player_id_,
                current_player_color_,
                current_phase_,
                player_token_locations_,
                hex_meeples_,
                trade_posts_locations_,
                common_goods_,
                rare_goods_,
                trade_routes_,
                next_route_id_,
                moves_history_,
                cumulative_returns_,
                is_terminal_,
                last_was_income_,
                missing_meeples_,
                final_round_end_seat_,
                game_end_triggered_by_player_,
                game_end_reason_
            });
        }

        void Mali_BaState::UndoAction(Player player, Action action) {
            SPIEL_CHECK_FALSE(undo_stack_.empty());
            const StateSnapshot& last_state = undo_stack_.back();

            current_player_id_ = last_state.current_player_id_;
            current_player_color_ = last_state.current_player_color_;
            current_phase_ = last_state.current_phase_;
            player_token_locations_ = last_state.player_token_locations_;
            hex_meeples_ = last_state.hex_meeples_;
            trade_posts_locations_ = last_state.trade_posts_locations_;
            common_goods_ = last_state.common_goods_;
            rare_goods_ = last_state.rare_goods_;
            trade_routes_ = last_state.trade_routes_;
            next_route_id_ = last_state.next_route_id_;
            moves_history_ = last_state.moves_history_;
            cumulative_returns_ = last_state.cumulative_returns_;
            last_was_income_ = last_state.last_was_income_;
            missing_meeples_ = last_state.missing_meeples_;
            final_round_end_seat_ = last_state.final_round_end_seat_;
            game_end_triggered_by_player_ = last_state.game_end_triggered_by_player_;
            game_end_reason_ = last_state.game_end_reason_;

            undo_stack_.pop_back();

            if (!history_.empty()) {
                history_.pop_back();
            }
            if (move_number_ > 0) {
                move_number_--;
            }

            ClearCaches();
            is_terminal_ = false;
        }

        std::string Mali_BaState::InformationStateString(Player player) const { return ObservationString(player); }
        std::string Mali_BaState::ObservationString(Player player) const { return ToString(); }

        bool Mali_BaState::IsTerminal() const {
            if (is_terminal_) return true;

            // Hard limit: max game length (including near-win extension). A training
            // limit, not a game rule: off (end_at_max_play_moves = false) in human play.
            if (GetGame()->GetRules().end_at_max_play_moves &&
                PlayMoveCount() >= GetGame()->GetMaxPlayMoves() + GetGame()->GetNearWinExtensionMoves()) {
                const_cast<Mali_BaState*>(this)->is_terminal_ = true;
                const_cast<Mali_BaState*>(this)->game_end_reason_ = "Max game length reached";
                const_cast<Mali_BaState*>(this)->winning_player_ = -1;
                return true;
            }

            // Rule: game ends if a player has no legal moves at the start of their turn.
            // We check the cache only (never call LegalActions() from inside IsTerminal()
            // — that would recurse). The cache is populated by GetLegalActionsAndCounts()
            // during normal game-loop evaluation.
            if (current_phase_ == Phase::kPlay && cached_legal_actions_result_.has_value()) {
                if (cached_legal_actions_result_->actions.empty()) {
                    const_cast<Mali_BaState*>(this)->is_terminal_ = true;
                    const_cast<Mali_BaState*>(this)->game_end_reason_ = "No legal moves end-game condition";
                    const_cast<Mali_BaState*>(this)->winning_player_ = -1;
                    return true;
                }
            }

            // Player-driven win conditions.
            const bool last_turn_each = GetGame()->GetRules().end_game_last_turn_each;
            if (!GetGame()->GetRules().end_game_finish_round && !last_turn_each) {
                if (MaybeFinalReturns().has_value()) {
                    const_cast<Mali_BaState*>(this)->is_terminal_ = true;
                    return true;
                }
                return false;
            }

            // end_game_finish_round: a met win condition starts the final round (the
            // first trigger, with its player and reason, is kept; MaybeFinalReturns is
            // not called again, since it would overwrite them). The game ends when the
            // round's start seat is due to begin a new turn, so every player has had the
            // same number of turns; final scoring then decides the winner as before.
            // end_game_last_turn_each: the same, but the game ends when the turn comes
            // back to the player who triggered it, so each other player has had exactly
            // one more turn. DoApplyAction refreshes this after every action, so the
            // trigger is seen before its player's turn ends or just after it passed on,
            // never at the start of that player's next turn.
            if (final_round_end_seat_ < 0) {
                if (!MaybeFinalReturns().has_value()) return false;
                final_round_end_seat_ = last_turn_each ? game_end_triggered_by_player_
                                                       : MainPlayStartSeat();
            }
            if (current_phase_ == Phase::kPlay && current_player_id_ == final_round_end_seat_) {
                const_cast<Mali_BaState*>(this)->is_terminal_ = true;
                return true;
            }
            return false;
        }

        Player Mali_BaState::MainPlayStartSeat() const {
            const int seat = GetGame()->GetRules().main_play_start_seat;
            return (seat >= 0 && seat < NumPlayers()) ? seat : 0;
        }

        // Rank points (longest route, region control) for players sorted best first;
        // a value of 0 scores nothing. rank_tie_scoring = full (the 0.8D rule): every
        // player tied for a place gets that place's points and the places they would
        // otherwise take are skipped. share: tied players split the points of all the
        // places they cover, rounded down (two tied for 1st with 11/7/4: 9 each).
        static void AwardRankPoints(const std::vector<std::pair<int, Player>>& sorted,
                                    const std::vector<int>& points, bool share,
                                    std::vector<double>& out) {
            const int places = static_cast<int>(points.size());
            for (int i = 0; i < static_cast<int>(sorted.size()) && i < places;) {
                if (sorted[i].first == 0) break;
                int j = i + 1;
                while (j < static_cast<int>(sorted.size()) && sorted[j].first == sorted[i].first) ++j;
                int award = points[i];
                if (share) {
                    int total = 0;
                    for (int k = i; k < j && k < places; ++k) total += points[k];
                    award = total / (j - i);
                }
                for (int k = i; k < j; ++k) out[sorted[k].second] += award;
                i = j;
            }
        }

        absl::optional<std::vector<double>> Mali_BaState::MaybeFinalReturns() const {
            const GameRules& rules = GetGame()->GetRules();

            for (Player p = 0; p < game_->NumPlayers(); ++p) {
                PlayerColor player_color = GetPlayerColor(p);
                int player_route_count = 0;
                for (const auto& route : trade_routes_) {
                    if (route.owner == player_color && route.active) {
                        player_route_count++;
                    }
                }

                // =============================================================
                // First check end-game *requirements* - they don't trigger the end-game
                // but the game can't end withouth them. If these fail, don't bother
                // checking for potential end-game *conditions*...they are irrelevant
                // =============================================================

                // === 1. Whether the player has at least 2 trade routes and that rule is active
                // If the rule is active...
                if (rules.end_game_req_num_routes > 0) {
                    if (player_route_count < rules.end_game_req_num_routes) {
                        LOG_DEBUG("Player ", p, " needs ", rules.end_game_req_num_routes - player_route_count, " more routes for other end-game conditions");
                        continue;
                    }
                    LOG_DEBUG("Player ", p, " has ", player_route_count, " active trade routes");
                }

                // =============================================================
                // Now check end-game *conditions* - all requirements are met but
                // have they reached one of these conditions that will end the game?
                // =============================================================

                // === 1. Having X or more unique rare goods in inventory. If it's set to -1 in the rules,
                // === this end-game condition does not apply
                if (rules.end_game_cond_num_rare_goods > 0) {
                    int unique_rare_count = 0;
                    std::string rare_goods_debug;
                    for (const auto& [good_name, good_count] : rare_goods_[p]) {
                        if (good_count > 0) {
                            unique_rare_count++;
                            rare_goods_debug += good_name + ":" + std::to_string(good_count) + " ";
                        }
                    }
                    // Log when approaching win condition (helps diagnose missed triggers)
                    if (unique_rare_count >= (rules.end_game_cond_num_rare_goods - 2) &&
                        current_phase_ == Phase::kPlay) {
                        LOG_WARN("WIN CHECK: Player ", p, " has ", player_route_count, " routes and ",
                                 unique_rare_count, "/", rules.end_game_cond_num_rare_goods,
                                 " unique rare goods. [", rare_goods_debug, "]");
                    }

                    if (unique_rare_count >= rules.end_game_cond_num_rare_goods) {
                        game_end_triggered_by_player_ = p;
                        game_end_reason_ = "Rare goods end-game condition";
                        LOG_WARN("GAME END TRIGGER: Player ", p, " has reached the rare good end-game condition (",
                                unique_rare_count, "/", rules.end_game_cond_num_rare_goods, ")!");
                        LOG_WARN("Total moves in history: ", history_.size());
                        return std::vector<double>();
                    }
                }

                // === 2. Having declared X or more trade routes. If it's set to -1 in the rules,
                // === this end-game condition does not apply
                // Check trade route end-game condition
                if (rules.end_game_cond_num_routes > 0 && player_route_count >= rules.end_game_cond_num_routes) {
                    game_end_triggered_by_player_ = p;
                    game_end_reason_ = "Trade route end-game condition";
                    LOG_DEBUG("🎉 GAME END TRIGGER: Player ", p, " has reached the trade route end-game condition (", 
                            player_route_count, "/", rules.end_game_cond_num_routes, ")! 🎉");
                    LOG_DEBUG("Total moves in history: ", history_.size());

                    return std::vector<double>();
                }

                // === 3. Having declared a trade route through Timbuktu that goes to the coast. 
                // === If it's set to false in the rules, this end-game condition does not apply
                // Check trade route Desert --> Timbuktu --> Coast condition
                const std::set<HexCoord>& coastal_hexes = GetGame()->GetCoastalHexes();
                if (rules.end_game_cond_timbuktu_to_coast && !coastal_hexes.empty()) {
                    for (const auto& route : trade_routes_) {
                        if (route.owner == GetPlayerColor(p) && route.active) {
                            bool timbuktu_found = false;
                            bool coast_found = false;
                            bool desert_found = false;
                            int other_cities_count = 0;

                            for (const auto& hex : route.hexes) {
                                const City* city = GetGame()->GetCityAt(hex);
                                if (city) {
                                    if (city->id == GetCityID("Timbuktu")) {
                                        timbuktu_found = true;
                                    // Oudane and Agadez (1 and 9) are the two desert cities
                                    } else if (city->id == GetCityID("Agadez") || city->id == GetCityID("Oudane")) {
                                        desert_found = true;
                                    } else {
                                        other_cities_count++;
                                    }
                                }

                                if (coastal_hexes.count(hex)) {
                                    coast_found = true;
                                }
                            }
                            // Now check the full condition Desert + Timbuktu + two other cities + the coast
                            if (timbuktu_found && coast_found && desert_found && other_cities_count >= 2) {
                                LOG_DEBUG("GAME END TRIGGER: Player ", p, " connected Timbuktu to the coast via a trade route with at least 3 other cities.");
                                LOG_DEBUG("Total moves in history: ", history_.size());
                                // Track who triggered the end and why
                                game_end_triggered_by_player_ = p;
                                game_end_reason_ = "Trade route Timbuktu - coast end-game condition";

                                return std::vector<double>();
                            }
                        }
                    } 
                }

                // === 4: Having a rare good from each region (or N regions). If it's set to false
                // === in the rules,this end-game condition does not apply
                if (rules.end_game_cond_rare_good_each_region) {
                    // Rare goods from what number of regions is set in the INI file or defaults to 5 
                    int num_regions_needed = rules.end_game_cond_rare_good_num_regions;
                    // Track which regions we have rare goods from
                    std::set<int> regions_with_rare_goods;
                    
                    // Go through each rare good this player has
                    for (const auto& [good_name, good_count] : rare_goods_[p]) {
                        if (good_count > 0) {
                            // Find which city produces this rare good
                            for (const auto& city : GetGame()->GetCities()) {
                                if (city.rare_good == good_name) {
                                    // Get the region this city is in
                                    int region_id = GetGame()->GetRegionForHex(city.location);
                                    if (region_id != -1) {
                                        regions_with_rare_goods.insert(region_id);
                                    }
                                    break; // Found the city, no need to continue searching
                                }
                            }
                        }
                    }                    
                    // Count total number of regions in the game
                    int total_regions = 0;
                    for (int i = 1; i <= 6; ++i) { // Based on your ini file showing regions 1-6
                        if (!GetGame()->GetRegionName(i).empty() && 
                            GetGame()->GetRegionName(i).find("Unknown") == std::string::npos) {
                            total_regions++;
                        }
                    }                    
                    // WIN CHECK: log when approaching the region win condition
                    // if ((int)regions_with_rare_goods.size() >= (num_regions_needed - 2) &&
                    // current_phase_ == Phase::kPlay) {
                    // std::string covered_str, missing_str;
                    // for (int rid : regions_with_rare_goods)
                    // covered_str += GetGame()->GetRegionName(rid) + " ";
                    // for (int i = 1; i <= 6; ++i) {
                    // std::string rname = GetGame()->GetRegionName(i);
                    // if (!rname.empty() && rname.find("Unknown") == std::string::npos &&
                    // regions_with_rare_goods.find(i) == regions_with_rare_goods.end())
                    // missing_str += rname + " ";
                    // }
                    // LOG_WARN("REGION WIN CHECK: Player ", p, " has ", player_route_count,
                    // " routes and ", regions_with_rare_goods.size(), "/", num_regions_needed,
                    // " regions. Covered=[", covered_str, "] Missing=[", missing_str, "]");
                    // }
                    // Check if player has rare goods from all regions
                    if ((int)regions_with_rare_goods.size() >= std::min(total_regions, num_regions_needed)) {
                        LOG_DEBUG("🎉 GAME END TRIGGER: Player ", p, " has rare goods from ", 
                            regions_with_rare_goods.size(), " regions! 🎉");
                        LOG_DEBUG("Regions covered: ", regions_with_rare_goods.size(), "/", total_regions);
                        
                        // Debug info - show which rare goods from which regions
                        std::string debug_info = "Rare goods by region: ";
                        for (int region_id : regions_with_rare_goods) {
                            debug_info += GetGame()->GetRegionName(region_id) + ", ";
                        }
                        LOG_DEBUG(debug_info);
                        
                        game_end_triggered_by_player_ = p;
                        game_end_reason_ = "Rare good from " + std::to_string(num_regions_needed) +
                                           " regions end-game condition";
                        
                        return std::vector<double>();
                    }
                }                
            }

            // === 999. Player-independent end-game condition.
            // Check to see if we've exceeded the maximum game length (including near-win extension).
            if (GetGame()->GetRules().end_at_max_play_moves &&
                PlayMoveCount() >= GetGame()->GetMaxPlayMoves() + GetGame()->GetNearWinExtensionMoves()) {
                LOG_DEBUG("GAME END TRIGGER: Maximum game length of ", GetGame()->GetMaxPlayMoves() + GetGame()->GetNearWinExtensionMoves(), " moves has been reached.");
                return std::vector<double>();
            }

            return absl::nullopt;
        }

        std::vector<int> Mali_BaState::GetMissingMeeples() const {
            return std::vector<int>(missing_meeples_.begin(), missing_meeples_.begin() + NumPlayers());
        }

        int Mali_BaState::MissingMeeplePoints(Player player) const {
            return missing_meeples_[player] * GetGame()->GetRules().traders_shortfall_points;
        }

        std::string Mali_BaState::GetScoreBreakdownString() const {
            const GameRules& rules = GetGame()->GetRules();
            const int n = NumPlayers();

            std::vector<double> infrastructure_scores(n, 0.0);
            std::vector<int>    post_counts(n, 0);
            std::vector<int>    center_counts(n, 0);
            std::vector<double> unique_goods_scores(n, 0.0);
            std::vector<double> longest_route_scores(n, 0.0);
            std::vector<double> region_control_scores(n, 0.0);
            std::vector<double> regions_crossed_scores(n, 0.0);

            // Infrastructure
            for (Player p = 0; p < n; ++p) {
                PlayerColor pc = GetPlayerColor(p);
                for (const auto& [hex, posts] : trade_posts_locations_) {
                    for (const auto& post : posts) {
                        if (post.owner != pc) continue;
                        if (post.type == TradePostType::kPost) {
                            post_counts[p]++;
                            infrastructure_scores[p] += rules.score_trading_post;
                        } else if (post.type == TradePostType::kCenter) {
                            center_counts[p]++;
                            infrastructure_scores[p] += rules.score_trading_center;
                        }
                    }
                }
            }

            // Unique goods sets
            for (Player p = 0; p < n; ++p) unique_goods_scores[p] = GoodsSetPoints(p);

            // Longest route ranking
            std::vector<std::pair<int, Player>> route_lengths;
            std::vector<int> route_counts(n, 0);
            std::vector<int> longest_route(n, 0);
            for (Player p = 0; p < n; ++p) {
                for (const auto& route : trade_routes_) {
                    if (route.owner == GetPlayerColor(p) && route.active) {
                        route_counts[p]++;
                        longest_route[p] = std::max(longest_route[p], (int)route.hexes.size());
                    }
                }
                route_lengths.push_back({longest_route[p], p});
            }
            std::sort(route_lengths.rbegin(), route_lengths.rend());
            AwardRankPoints(route_lengths, rules.score_longest_routes, GetGame()->GetRules().rank_ties_share, longest_route_scores);

            // Region control
            std::vector<int> valid_region_ids = GetGame()->GetValidRegionIds();
            for (int region_id : valid_region_ids) {
                std::vector<std::pair<int, Player>> rc;
                for (Player p = 0; p < n; ++p) {
                    int cnt = 0;
                    for (const auto& [hex, posts] : trade_posts_locations_) {
                        if (GetGame()->GetRegionForHex(hex) != region_id) continue;
                        for (const auto& post : posts)
                            if (post.owner == GetPlayerColor(p) && post.type == TradePostType::kCenter)
                                cnt++;
                    }
                    rc.push_back({cnt, p});
                }
                std::sort(rc.rbegin(), rc.rend());
                AwardRankPoints(rc, rules.score_region_control, GetGame()->GetRules().rank_ties_share, region_control_scores);
            }

            // Regions crossed per route
            for (Player p = 0; p < n; ++p) {
                for (const auto& route : trade_routes_) {
                    if (route.owner != GetPlayerColor(p) || !route.active) continue;
                    std::set<int> crossed;
                    for (const auto& hex : route.hexes) {
                        int rid = GetGame()->GetRegionForHex(hex);
                        if (rid != -1) crossed.insert(rid);
                    }
                    int num_r = (int)crossed.size();
                    auto it = rules.score_regions_crossed.find(num_r);
                    if (it != rules.score_regions_crossed.end())
                        regions_crossed_scores[p] += it->second;
                }
            }

            // Rare goods per player (for display)
            std::vector<std::map<std::string,int>> rare(n);
            std::vector<int> unique_rare_count(n, 0);
            for (Player p = 0; p < n; ++p) {
                for (const auto& [name, count] : GetPlayerRareGoods(p))
                    if (count > 0) { rare[p][name] = count; unique_rare_count[p]++; }
            }

            // Build string
            std::string out;
            out += "\n========== FINAL SCORE BREAKDOWN ==========\n";
            for (Player p = 0; p < n; ++p) {
                const double bonus = (p == game_end_triggered_by_player_) ? rules.end_game_trigger_bonus : 0;
                double total = infrastructure_scores[p] + unique_goods_scores[p]
                             + longest_route_scores[p] + region_control_scores[p]
                             + regions_crossed_scores[p] + bonus - MissingMeeplePoints(p);
                out += absl::StrCat("Player ", p + 1, " (", PlayerColorToString(GetPlayerColor(p)), ")"
                                    "  TOTAL: ", total, "\n");
                out += absl::StrCat("  Posts (", post_counts[p], "x", rules.score_trading_post,
                                    ") + Centers (", center_counts[p], "x", rules.score_trading_center,
                                    "):  ", infrastructure_scores[p], " pts\n");
                out += absl::StrCat("  Routes: ", route_counts[p],
                                    "  (longest=", longest_route[p], " hexes)\n");
                out += absl::StrCat("  Unique goods sets:            ", unique_goods_scores[p], " pts\n");
                out += absl::StrCat("  Longest route ranking:        ", longest_route_scores[p], " pts\n");
                out += absl::StrCat("  Regions crossed (per route):  ", regions_crossed_scores[p], " pts\n");
                out += absl::StrCat("  Region control:               ", region_control_scores[p], " pts\n");
                if (MissingMeeplePoints(p) != 0)
                    out += absl::StrCat("  Missing meeples (", missing_meeples_[p], "x",
                                        rules.traders_shortfall_points, "):  ",
                                        -MissingMeeplePoints(p), " pts\n");
                if (bonus != 0)
                    out += absl::StrCat("  Ending the game:              ", bonus, " pts\n");
                // Rare goods inventory
                if (!rare[p].empty()) {
                    out += "  Rare goods (";
                    out += std::to_string(unique_rare_count[p]);
                    out += " unique):  ";
                    bool first = true;
                    for (const auto& [name, cnt] : rare[p]) {
                        if (!first) out += ", ";
                        out += name + " x" + std::to_string(cnt);
                        first = false;
                    }
                    out += "\n";
                }
            }
            out += "============================================\n";
            return out;
        }

        // Points for one player's goods as sets. A set holds at most one good of each
        // type and at most set_max_kinds types (0 = no limit); only the best
        // sets_scored sets score (0 = all); rare goods count when sets_include_rare.
        // Sets are built largest first: set t gets as many types as are left, where
        // G(t) = sum over types of min(count, t) bounds the first t sets together (each
        // set takes a type at most once). Taking the most each time maximises every
        // partial sum, and the points table rises ever faster, so this split scores
        // most. With no limits it is the 0.8D rule exactly: set t holds every type of
        // which the player has t or more.
        int Mali_BaState::GoodsSetPoints(Player player) const {
            const GameRules& rules = GetGame()->GetRules();
            // Goods by type, as the 0.8D code counted them (a rare good with a common
            // good's name, which never happens, would add to it).
            std::map<std::string, int> by_type;
            for (const auto& [name, count] : GetPlayerCommonGoods(player))
                if (count > 0) by_type[name] = count;
            if (rules.sets_include_rare) {
                for (const auto& [name, count] : GetPlayerRareGoods(player))
                    if (count > 0) by_type[name] += count;
            }
            std::vector<int> counts;
            for (const auto& [name, count] : by_type) counts.push_back(count);
            if (counts.empty()) return 0;
            // With no cap on kinds there are at most max_count sets; with set_max_kinds
            // the goods a capped set leaves out make further sets (ten single goods with
            // a cap of 8: sets of 8 and 2), so the loop runs until nothing is left.
            int total_goods = 0;
            for (int c : counts) total_goods += c;
            const int num_sets = rules.sets_scored > 0 ? std::min(rules.sets_scored, total_goods) : total_goods;
            auto points = [&rules](int size) {
                if (size <= 0) return 0;
                const int listed = rules.score_unique_goods.rbegin()->first;
                if (size > listed) {
                    return rules.score_unique_goods.rbegin()->second
                         + (size - listed) * rules.score_unique_goods_bonus;
                }
                auto it = rules.score_unique_goods.find(size);
                return it != rules.score_unique_goods.end() ? it->second : 0;
            };
            int total = 0, used = 0;
            for (int t = 1; t <= num_sets; ++t) {
                int g = 0;
                for (int c : counts) g += std::min(c, t);
                int size = g - used;
                if (rules.set_max_kinds > 0) size = std::min(size, rules.set_max_kinds);
                if (size <= 0) break;
                total += points(size);
                used += size;
            }
            return total;
        }

        // Current score of every player, computed exactly as at game end. Returns()
        // uses this for the final result; the observer uses it (with logging off)
        // for the optional score planes, so the network sees the same numbers that
        // decide the game. Valid for non-terminal states: it scores the position as
        // if the game ended now.
        std::vector<double> Mali_BaState::ComputeScores(bool log_breakdown) const {
            std::vector<double> scores(NumPlayers(), 0.0);
            const GameRules& rules = GetGame()->GetRules();

            std::vector<double> infrastructure_scores(NumPlayers(), 0.0);
            std::vector<double> unique_goods_scores(NumPlayers(), 0.0);
            std::vector<double> longest_route_scores(NumPlayers(), 0.0);
            std::vector<double> region_control_scores(NumPlayers(), 0.0);
            std::vector<double> regions_crossed_scores(NumPlayers(), 0.0);

            // --- 1. Trading posts (4 pts) and centers (8 pts) ---
            for (Player p = 0; p < NumPlayers(); ++p) {
                PlayerColor p_color = GetPlayerColor(p);
                for (const auto& [hex, posts] : trade_posts_locations_) {
                    for (const auto& post : posts) {
                        if (post.owner != p_color) continue;
                        if (post.type == TradePostType::kPost)
                            infrastructure_scores[p] += rules.score_trading_post;
                        else if (post.type == TradePostType::kCenter)
                            infrastructure_scores[p] += rules.score_trading_center;
                    }
                }
            }

            // --- 2. Unique resource sets (GoodsSetPoints) ---
            for (Player p = 0; p < NumPlayers(); ++p) unique_goods_scores[p] = GoodsSetPoints(p);

            // --- 3. Longest route bonus (1st=11, 2nd=7, 3rd=4; ties share) ---
            std::vector<std::pair<int, Player>> player_route_lengths;
            for (Player p = 0; p < NumPlayers(); ++p) {
                int longest = 0;
                for (const auto& route : trade_routes_) {
                    if (route.owner == GetPlayerColor(p) && route.active)
                        longest = std::max(longest, (int)route.hexes.size());
                }
                player_route_lengths.push_back({longest, p});
            }
            std::sort(player_route_lengths.rbegin(), player_route_lengths.rend());
            AwardRankPoints(player_route_lengths, rules.score_longest_routes, GetGame()->GetRules().rank_ties_share, longest_route_scores);

            // --- 4. Region control: most centers per region (11/7/4) ---
            std::vector<int> valid_region_ids = GetGame()->GetValidRegionIds();
            for (int region_id : valid_region_ids) {
                std::vector<std::pair<int, Player>> region_control;
                for (Player p = 0; p < NumPlayers(); ++p) {
                    int centers_in_region = 0;
                    for (const auto& [hex, posts] : trade_posts_locations_) {
                        if (GetGame()->GetRegionForHex(hex) != region_id) continue;
                        for (const auto& post : posts) {
                            if (post.owner == GetPlayerColor(p) &&
                                post.type == TradePostType::kCenter)
                                centers_in_region++;
                        }
                    }
                    region_control.push_back({centers_in_region, p});
                }
                std::sort(region_control.rbegin(), region_control.rend());
                AwardRankPoints(region_control, rules.score_region_control, GetGame()->GetRules().rank_ties_share, region_control_scores);
            }

            // --- 5. Regions crossed per route ---
            for (Player p = 0; p < NumPlayers(); ++p) {
                PlayerColor p_color = GetPlayerColor(p);
                for (const auto& route : trade_routes_) {
                    if (route.owner != p_color || !route.active) continue;
                    std::set<int> regions_crossed;
                    for (const auto& hex : route.hexes) {
                        int region_id = GetGame()->GetRegionForHex(hex);
                        if (region_id != -1) regions_crossed.insert(region_id);
                    }
                    int num_regions = (int)regions_crossed.size();
                    if (num_regions > 0) {
                        auto it = rules.score_regions_crossed.find(num_regions);
                        if (it != rules.score_regions_crossed.end())
                            regions_crossed_scores[p] += it->second;
                    }
                }
            }

            // --- Combine ---
            for (Player p = 0; p < NumPlayers(); ++p) {
                scores[p] = infrastructure_scores[p] +
                            unique_goods_scores[p] +
                            longest_route_scores[p] +
                            region_control_scores[p] +
                            regions_crossed_scores[p] +
                            (p == game_end_triggered_by_player_ ? rules.end_game_trigger_bonus : 0) -
                            MissingMeeplePoints(p);

                if (!log_breakdown) continue;
                LOG_DEBUG("--- Player ", p, " (", PlayerColorToString(GetPlayerColor(p)), ") Score: ", scores[p], " ---");
                LOG_DEBUG("  - Posts & Centers:     ", infrastructure_scores[p]);
                LOG_DEBUG("  - Unique Goods Sets:   ", unique_goods_scores[p]);
                LOG_DEBUG("  - Longest Route Bonus: ", longest_route_scores[p]);
                LOG_DEBUG("  - Region Control:      ", region_control_scores[p]);
                LOG_DEBUG("  - Regions Crossed:     ", regions_crossed_scores[p]);
            }
            if (log_breakdown) LOG_DEBUG("========================================");
            return scores;
        }

        std::vector<double> Mali_BaState::Returns() const {
            if (!IsTerminal()) {
                // For non-terminal states, it's just the sum of rewards so far.
                return cumulative_returns_;
            }

            const auto& training_params = GetGame()->GetTrainingParameters();

            if (PlayMoveCount() >= GetGame()->GetMaxPlayMoves()) {
                LOG_DEBUG("======== GAME END: MAX LENGTH REACHED — scoring normally ========");
            }

            LOG_DEBUG("======== FINAL SCORE CALCULATION ========");
            LOG_DEBUG("Moves in history: ", history_.size());
            std::vector<double> scores = ComputeScores(/*log_breakdown=*/true);
            
            double max_score = -1.0 * std::numeric_limits<double>::infinity();
            for (double score : scores) {
                if (score > max_score) {
                    max_score = score;
                }
            }

            if (max_score <= 0 && scores.size() > 0) {
                return std::vector<double>(NumPlayers(), 0.0);
            }

            std::vector<Player> winners;
            for (Player p = 0; p < NumPlayers(); ++p) {
                if (scores[p] >= max_score - 1e-6) { 
                    winners.push_back(p);
                }
            }

            std::vector<double> returns(NumPlayers(), 0.0);
            // A game that ran out of moves was not won by anybody. Previously the
            // score leader still received the full 1.0 win reward here, and only the
            // separate max_moves_penalty below distinguished the two outcomes -- so
            // with max_moves_penalty at -0.6 a timeout leader ended on +0.40 against
            // a real win's +1.00. That 0.6 gap is the entire signal the value head
            // has for telling "I won" from "I was ahead when time ran out", and with
            // most games timing out it was weak enough that predicting a constant
            // was competitive. timeout_leader_reward makes it tunable (1.0 preserves
            // the old behaviour exactly).
            const bool timed_out = GetGame()->GetRules().end_at_max_play_moves &&
                (int)PlayMoveCount() >= GetGame()->GetMaxPlayMoves();
            if (winners.size() == 1) {
                returns[winners[0]] =
                    timed_out ? training_params.timeout_leader_reward : 1.0;
                // Bonus for Rare goods wins to counteract Timbuktu mode collapse
                if (training_params.rare_goods_bonus != 0.0 &&
                    game_end_reason_.find("Rare good") != std::string::npos) {
                    returns[winners[0]] += training_params.rare_goods_bonus;
                    LOG_DEBUG("Rare goods win bonus applied: bonus=", training_params.rare_goods_bonus,
                             " total_return=", returns[winners[0]]); 
                }
                // Add loss penalty to non-winners
                for (Player p = 0; p < NumPlayers(); ++p) {
                    LOG_DEBUG("winners[0]= ",winners[0],"; p= ",p,";");
                    if (p != winners[0] && training_params.loss_penalty != -1.0) {
                        returns[p] += training_params.loss_penalty;
                        LOG_DEBUG("returns[",p,"] = ",returns[p],";");
                    }
                }
                // Bonus for winning quickly (under quick_win_threshold moves)
                if (training_params.quick_win_bonus != 0.0 &&
                    training_params.quick_win_threshold > 0 &&
                    PlayMoveCount() < training_params.quick_win_threshold) {
                    returns[winners[0]] += training_params.quick_win_bonus;
                    LOG_DEBUG("Quick win bonus applied: moves=", history_.size(),
                              " threshold=", training_params.quick_win_threshold,
                              " bonus=", training_params.quick_win_bonus);
                }
            } else if (winners.size() > 1 && winners.size() < NumPlayers()) {
                for (Player p : winners) {
                    returns[p] = training_params.draw_penalty; // Tie for the win is a draw
                }
                // Add loss penalty to non-winners
                for (Player p = 0; p < NumPlayers(); ++p) {
                    if (std::find(winners.begin(), winners.end(), p) == winners.end() && training_params.loss_penalty != -1.0) {
                        returns[p] += training_params.loss_penalty;
                    }
                }
            } else {
                for (Player p = 0; p < NumPlayers(); ++p) {
                    returns[p] = training_params.draw_penalty;
                }
            }

            // Penalty for games that reached the move limit (discourages stalling)
            if (training_params.max_moves_penalty != 0.0 && timed_out) {
                for (Player p = 0; p < NumPlayers(); ++p) {
                    returns[p] += training_params.max_moves_penalty;
                }
                LOG_DEBUG("Max moves penalty applied: ", training_params.max_moves_penalty);
            }

            LOG_DEBUG("Returns (win/loss/draw): ", absl::StrJoin(returns, ", "));
            return returns;
        }

        // =======================================================================
        // This function hands out intermediate rewards that are in addition to the 
        // game end rewards
        // =======================================================================
        std::vector<double> Mali_BaState::Rewards() const {
            int max_moves;
            std::vector<double> rewards(game_->NumPlayers(), 0.0);

            if (IsTerminal()) {
                return std::vector<double>(game_->NumPlayers(), 0.0);
            }

            // Get training parameters from game
            const auto& training_params = GetGame()->GetTrainingParameters();
            max_moves = GetGame()->GetMaxPlayMoves();  // Play moves only, matches PlayMoveCount()

            // --- Reward shaping strategy: Time Penalty ---
            // Add a small penalty to the current player for taking a turn.
            // This encourages finishing the game faster.
            // Increase the severity as time goes on.
            if (current_player_id_ >= 0 && current_player_id_ < rewards.size()) {
                int moves = PlayMoveCount();
                // Use floating-point division to compute tier thresholds correctly.
                // Tiers: 0-33% = 1x, 33-57% = 2x, 57-80% = 4x, 80%+ = 7x
                if (moves > 0 && moves <= std::trunc(1.0/3*max_moves)) {
                    rewards[current_player_id_] += training_params.time_penalty;
                }
                else if (moves > std::trunc(1.0/3*max_moves) && moves <= std::trunc(1.7/3*max_moves)) {
                    rewards[current_player_id_] += (2*training_params.time_penalty);
                }
                else if (moves > std::trunc(1.7/3*max_moves) && moves <= std::trunc(2.4/3*max_moves)) {
                    rewards[current_player_id_] += (4*training_params.time_penalty);
                }
                else if (moves > std::trunc(2.4/3*max_moves)) {
                    rewards[current_player_id_] += (7*training_params.time_penalty);
                }
                // if (moves > training_params.quick_win_threshold) {
                //     // Do linear penalty increases after the threshold move
                //     rewards[current_player_id_] += training_params.time_penalty;
                // }
                // else {
                //     // Calculate the penalty using an exponential that crosses over
                //     // the linear amount at the quick_win_threshold 
                //     // (i.e. the penalty amounts are same when moves == threshold move)
                //     double pen_pos = -1.0 * training_params.time_penalty;
                //     double factor = std::log(training_params.quick_win_threshold) / training_params.quick_win_threshold;
                //     double penalty = -1.0 / training_params.quick_win_threshold * (pen_pos * std::exp(factor * moves));
                //     rewards[current_player_id_] += penalty;
                //     LOG_DEBUG("Player ", current_player_id_, ", Move ", moves, ", Penalty = ", penalty);
                // }
            }

            if (moves_history_.empty()) {
                return rewards;
            }

            // Define reward values for easy tuning
            // constexpr double kUpgradeReward = 0.02;
            // constexpr double kTradeRouteReward = 0.04;
            // constexpr double kNewRareRegionReward = 0.08;
            // constexpr double kNewCommonGoodReward = 0.02;
            // constexpr double kKeyLocationPostReward = 0.03;

            const Move& last_move = moves_history_.back();
            Player player_who_moved = GetPlayerId(last_move.player);

            if (player_who_moved == kInvalidPlayer) {
                return rewards;
            }
            
            switch (last_move.type) {
                case ActionType::kPlaceTCenter: {
                    rewards[player_who_moved] += training_params.upgrade_reward;
                    break;
                }
                case ActionType::kTradeRouteCreate: {
                    rewards[player_who_moved] += training_params.trade_route_reward;
                    break;
                }
                case ActionType::kMancala: {
                    if (last_move.place_trading_post) {
                        const HexCoord& dest_hex = last_move.path.back();
                        bool is_key_location = false;

                        if (GetGame()->GetCoastalHexes().count(dest_hex) > 0) {
                            is_key_location = true;
                        }

                        const City* city = GetGame()->GetCityAt(dest_hex);
                        if (city != nullptr) {
                            // Use our helper to find the key city IDs dynamically
                            static const int timbuktu_id = GetCityID("Timbuktu");
                            static const int agadez_id = GetCityID("Agadez");
                            static const int oudane_id = GetCityID("Oudane");

                            if (city->id == timbuktu_id || city->id == agadez_id || city->id == oudane_id) {
                                is_key_location = true;
                            }
                        }

                        if (is_key_location) {
                            rewards[player_who_moved] += training_params.key_location_post_reward;
                        }
                    }
                    break;
                }
                case ActionType::kIncome: {
                    SPIEL_CHECK_FALSE(undo_stack_.empty());
                    const StateSnapshot& prev_state = undo_stack_.back();

                    // Reward for acquiring a new unique common good
                    const auto& common_before = prev_state.common_goods_[player_who_moved];
                    const auto& common_after = common_goods_[player_who_moved];
                    for (const auto& [good, count_after] : common_after) {
                        int count_before = common_before.count(good) ? common_before.at(good) : 0;
                        if (count_before == 0 && count_after > 0) {
                            rewards[player_who_moved] += training_params.new_common_good_reward;
                        }
                    }

                    // Reward for acquiring a rare good from a NEW region
                    const auto& rare_before = prev_state.rare_goods_[player_who_moved];
                    const auto& rare_after = rare_goods_[player_who_moved];

                    auto get_regions_for_goods = [&](const std::map<std::string, int>& goods_map) {
                        std::set<int> regions;
                        for (const auto& [good, count] : goods_map) {
                            if (count > 0) {
                                for (const auto& city : GetGame()->GetCities()) {
                                    if (city.rare_good == good) {
                                        regions.insert(GetGame()->GetRegionForHex(city.location));
                                        break;
                                    }
                                }
                            }
                        }
                        return regions;
                    };

                    std::set<int> regions_before = get_regions_for_goods(rare_before);
                    std::set<int> processed_new_regions;

                    for (const auto& [good, count_after] : rare_after) {
                        int count_before = rare_before.count(good) ? rare_before.at(good) : 0;
                        if (count_after > count_before) {
                            int new_region = -1;
                            for (const auto& city : GetGame()->GetCities()) {
                                if (city.rare_good == good) {
                                    new_region = GetGame()->GetRegionForHex(city.location);
                                    break;
                                }
                            }
                            
                            if (new_region != -1 && regions_before.find(new_region) == regions_before.end() && processed_new_regions.find(new_region) == processed_new_regions.end()) {
                                rewards[player_who_moved] += training_params.new_rare_region_reward;
                                processed_new_regions.insert(new_region);
                            }
                        }
                    }
                    break;
                }
                default:
                    break;
            }

            return rewards;
        }


        void Mali_BaState::ObservationTensor(Player player, absl::Span<float> values) const {
            // 1. Get the game object.
            std::shared_ptr<const Game> game = State::GetGame();
            SPIEL_CHECK_TRUE(game != nullptr);
            
            // 2. Create the observer.
            std::shared_ptr<Observer> observer = game->MakeObserver(absl::nullopt, {});
            SPIEL_CHECK_TRUE(observer != nullptr);

            // 3. Use our local allocator to get the tensor from the observer.
            VectorTensorAllocator allocator;
            observer->WriteTensor(*this, player, &allocator);

            // 4. Copy the data from the allocator's buffer into the provided span.
            const std::vector<float>& tensor_data = allocator.GetBuffer();
            SPIEL_CHECK_EQ(tensor_data.size(), values.size());
            std::copy(tensor_data.begin(), tensor_data.end(), values.begin());
        }

        void Mali_BaState::ClearCaches() {
            cached_legal_actions_result_ = absl::nullopt;
            // cached_legal_actions_ = absl::nullopt;
            // cached_legal_move_structs_ = absl::nullopt;
        }

        void Mali_BaState::RemoveMeepleAt(const HexCoord& hex, int index) {
            auto it = hex_meeples_.find(hex);
            if (it == hex_meeples_.end()) {
                LOG_WARN("Attempted to remove meeple from hex ", hex.ToString(), " which has no meeples.");
                return;
            }
            auto& meeples = it->second;
            if (index >= 0 && index < meeples.size()) {
                meeples.erase(meeples.begin() + index);
            } else {
                LOG_WARN("Attempted to remove meeple at invalid index ", index, " from hex ", hex.ToString());
            }
        }

        std::string Mali_BaState::PlayRandomMoveAndSerialize() {
            if (IsTerminal()) {
                LOG_WARN("PlayRandomMoveAndSerialize: Called on a terminal state.");
                return Serialize();
            }

            Action chosen_action = kInvalidAction;

            if (IsChanceNode()) {
                std::uniform_int_distribution<int> setup_dist(0, kNumSetupOutcomes - 1);
                chosen_action = kChanceSetupAction + setup_dist(rng_);
            } else {
                // *** THIS IS THE CORE LOGIC CHANGE ***
                Player current_player = CurrentPlayer();
                const auto& player_types = GetGame()->GetPlayerTypes();
                SPIEL_CHECK_LT(current_player, player_types.size());
                PlayerType type = player_types[current_player];

                switch (type) {
                    case PlayerType::kHuman:
                    case PlayerType::kAI:
                    case PlayerType::kHeuristic:
                        chosen_action = SelectHeuristicRandomAction();
                        break;
                }

                if (chosen_action == kInvalidAction) {
                    LOG_WARN("Action selection returned kInvalidAction, falling back to uniform random.");
                    std::vector<Action> legal_actions = LegalActions();
                    if (legal_actions.empty()) {
                        SpielFatalError("PlayRandomMoveAndSerialize: Fallback failed, no legal actions.");
                    }
                    std::uniform_int_distribution<int> dist(0, legal_actions.size() - 1);
                    chosen_action = legal_actions[dist(rng_)];
                }
            }

            ApplyAction(chosen_action);
            return Serialize();
        }

    } // namespace mali_ba
} // namespace open_spiel