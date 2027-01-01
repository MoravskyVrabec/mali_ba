# Usage: python analyze_log.py /home/robp/Downloads/train_run5.log
 
import tensorflow as tf
from tensorflow.keras import layers, models
import numpy as np
import collections
import re
import os
import random
# Import pyspiel here so all classes and functions in this file can see it.
try:
    import pyspiel
except ImportError:
    # Handle case where this file might be imported in an environment
    # without OpenSpiel built, e.g., for documentation generation.
    # This prevents the program from crashing on import.
    pyspiel = None
from pyspiel.mali_ba import log, LogLevel


# Extra functions
def get_training_parameters_from_game(game):
    """Extract training parameters from the C++ game object."""
    try:
        # Access training parameters from the game
        mali_ba_game = pyspiel.mali_ba.downcast_game(game)
        training_params = mali_ba_game.get_training_parameters()
        return {
            'draw_penalty': training_params.draw_penalty,
            'max_moves_penalty': training_params.max_moves_penalty,
            'quick_win_bonus': training_params.quick_win_bonus,
            'quick_win_threshold': training_params.quick_win_threshold
        }
    except Exception as e:
        print(f"Warning: Could not load training parameters from game: {e}")
        return {
            'draw_penalty': 0.0,  
            'max_moves_penalty': -0.2, 
            'quick_win_bonus': 0.2,
            'quick_win_threshold': 150
        }

# EMERGENCY MEMORY CLEANUP FUNCTION
def emergency_cleanup():
    """Call this if memory usage gets too high."""
    import gc
    import tensorflow as tf
    
    # Force garbage collection
    gc.collect()
    
    # Clear TensorFlow session if possible
    try:
        tf.keras.backend.clear_session()
    except:
        pass
    
    log(LogLevel.WARN, "Emergency memory cleanup performed")

# 7. PROCESS MEMORY MONITORING DECORATOR
def monitor_memory(func):
    """Decorator to monitor memory usage of functions."""
    import psutil
    import functools
    
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        process = psutil.Process(os.getpid())
        before = process.memory_info().rss / 1024 / 1024
        
        result = func(*args, **kwargs)
        
        after = process.memory_info().rss / 1024 / 1024
        if after - before > 50:  # If function used more than 50MB
            log(LogLevel.WARN, f"{func.__name__} used {after - before:.1f} MB")
        
        return result
    return wrapper

# A simple replay buffer
class ReplayBuffer:
    """Replay buffer with a bootstrap pool and four MCTS pools.

      timeout    ordinary timeouts (no near-win)   gets the remaining MCTS share
      nearwin    near-win timeouts                 near_win_pool_fraction
      raregoods  rare-goods wins                   raregoods_pool_fraction
      timbuktu   Timbuktu wins                     timbuktu_pool_fraction

    The timeout pool was called "natural" until 2026-10-01 and also held the
    Timbuktu wins, so their share of training depended on how many timeouts
    arrived: relaxing the culls in C004 would have cut it from ~18% to ~2-3%.
    With timbuktu_pool_fraction = 0, Timbuktu wins still go to the timeout pool
    (the old behaviour). File format and conversion of older saves: buffer_format.py.

    mcts_buffer_fraction sets the MCTS capacity share (vs bootstrap) and the batch
    ratio. Each MCTS pool's fraction sets both its capacity and its share of every
    batch, scaled by how full the pool is (see sample()). When a pool is short,
    the others make up the difference so the batch reaches the requested size.
    """
    def __init__(self, buffer_size, mcts_buffer_fraction: float = 0.8,
                 near_win_pool_fraction: float = 0.30,
                 raregoods_pool_fraction: float = 0.15,
                 replace_bootstrap_with_mcts: bool = False,
                 timbuktu_pool_fraction: float = 0.0):
        mcts_cap      = max(1, int(buffer_size * mcts_buffer_fraction))
        bootstrap_cap = max(1, buffer_size - mcts_cap)
        nearwin_cap   = max(1, int(mcts_cap * near_win_pool_fraction))
        raregoods_cap = max(1, int(mcts_cap * raregoods_pool_fraction))
        timbuktu_cap  = max(1, int(mcts_cap * timbuktu_pool_fraction))
        timeout_cap   = max(1, mcts_cap - nearwin_cap - raregoods_cap
                            - (timbuktu_cap if timbuktu_pool_fraction > 0 else 0))

        self.bootstrap_buffer      = collections.deque(maxlen=bootstrap_cap)
        self.mcts_timeout_buffer   = collections.deque(maxlen=timeout_cap)
        self.mcts_nearwin_buffer   = collections.deque(maxlen=nearwin_cap)
        self.mcts_raregoods_buffer = collections.deque(maxlen=raregoods_cap)
        self.mcts_timbuktu_buffer  = collections.deque(maxlen=timbuktu_cap)

        self.mcts_fraction               = mcts_buffer_fraction
        self.near_win_pool_fraction      = near_win_pool_fraction
        self.raregoods_pool_fraction     = raregoods_pool_fraction
        self.timbuktu_pool_fraction      = timbuktu_pool_fraction
        # Batch shares actually used by the most recent sample() (timeout, nearwin,
        # raregoods, timbuktu), after scaling by pool fill -- see sample().
        self.effective_pool_shares       = (0.0, 0.0, 0.0, 0.0)
        self.replace_bootstrap_with_mcts = replace_bootstrap_with_mcts

    def add(self, experience, is_bootstrap: bool = False, is_near_win: bool = False,
            is_rare_goods: bool = False, is_timbuktu: bool = False):
        if is_bootstrap:
            self.bootstrap_buffer.append(experience)
        elif is_near_win:
            self.mcts_nearwin_buffer.append(experience)
        elif is_rare_goods:
            self.mcts_raregoods_buffer.append(experience)
        elif is_timbuktu and self.timbuktu_pool_fraction > 0:
            self.mcts_timbuktu_buffer.append(experience)
        else:
            if (self.replace_bootstrap_with_mcts
                    and len(self.mcts_timeout_buffer) == self.mcts_timeout_buffer.maxlen):
                # Pool is full. Promote the oldest entry into the bootstrap pool
                # before the deque evicts it -- seeds bootstrap from scratch if empty.
                self.bootstrap_buffer.append(self.mcts_timeout_buffer[0])
            self.mcts_timeout_buffer.append(experience)

    def _mcts_pools(self):
        """(deque, configured fraction) for each MCTS pool, in shortfall-priority order."""
        rest = max(0.0, 1.0 - self.near_win_pool_fraction - self.raregoods_pool_fraction
                   - (self.timbuktu_pool_fraction if self.timbuktu_pool_fraction > 0 else 0.0))
        return [(self.mcts_timeout_buffer,   rest),
                (self.mcts_nearwin_buffer,   self.near_win_pool_fraction),
                (self.mcts_raregoods_buffer, self.raregoods_pool_fraction),
                (self.mcts_timbuktu_buffer,  max(0.0, self.timbuktu_pool_fraction))]

    def sample(self, batch_size):
        pools = self._mcts_pools()
        have_bootstrap = len(self.bootstrap_buffer) > 0
        have_mcts = any(len(p) > 0 for p, _ in pools)

        # Target counts: configured fractions, each scaled by how full its pool is.
        #
        # Unscaled, a pool's share of every batch was fixed no matter how little
        # it held. At the start of C002 the rare-goods pool held 4,838 positions
        # from ~9 games yet supplied 20% of every batch, so each was trained on
        # ~46 times in three hours while everything else got ~3 passes --
        # memorising nine games rather than learning rare-goods wins. Scaling by
        # fill (len / capacity) and renormalising leaves full pools exactly at
        # their configured fractions, and lets a sparse pool's share grow as real
        # examples accumulate. The timeout pool takes whatever remains.
        n_mcts_target = max(1, round(batch_size * self.mcts_fraction))
        w = [f * (len(p) / p.maxlen if p.maxlen else 1.0) for p, f in pools]
        wsum = sum(w)
        targets = [0] * len(pools)
        if wsum > 0:
            for i in range(1, len(pools)):
                targets[i] = max(0, round(n_mcts_target * w[i] / wsum))
        targets[0] = max(0, n_mcts_target - sum(targets[1:]))
        self.effective_pool_shares = tuple(t / n_mcts_target for t in targets)

        samples = []
        if have_mcts:
            n = [min(t, len(p)) for t, (p, _) in zip(targets, pools)]
            if have_bootstrap:
                # Bootstrap fills any shortfall.
                n_bootstrap = min(batch_size - sum(n), len(self.bootstrap_buffer))
            else:
                # No bootstrap: MCTS pools fill the batch, in priority order.
                n_bootstrap = 0
                shortfall = batch_size - sum(n)
                for i, (p, _) in enumerate(pools):
                    if shortfall <= 0:
                        break
                    extra = min(shortfall, len(p) - n[i])
                    n[i] += extra
                    shortfall -= extra
            for k, (p, _) in zip(n, pools):
                if k > 0:
                    samples += random.sample(list(p), k)
            if n_bootstrap > 0:
                samples += random.sample(list(self.bootstrap_buffer), n_bootstrap)
        else:
            k = min(batch_size, len(self.bootstrap_buffer))
            samples = random.sample(list(self.bootstrap_buffer), k)

        random.shuffle(samples)
        return np.array(samples, dtype=object)

    def __len__(self):
        return (len(self.bootstrap_buffer) +
                len(self.mcts_timeout_buffer) +
                len(self.mcts_nearwin_buffer) +
                len(self.mcts_raregoods_buffer) +
                len(self.mcts_timbuktu_buffer))

class SimpleAgent:
    # ** Accept num_players in constructor **
    def __init__(self, observation_shape, num_actions, num_players, learning_rate=0.001,
                 aux_targets=False, aux_win_type_weight=0.5, aux_moves_left_weight=1.0,
                 aux_route_target=False, aux_route_weight=1.0, policy_legal_mask=False):
        # Create two separate models
        self.policy_model = create_mali_ba_policy_network(observation_shape, num_actions)
        # With aux_targets the value network also predicts how the game ends (see
        # AUX_WIN_TYPES). value_model is then a view of its value output only, so
        # everything that saves, loads or distributes value weights sees the plain
        # network; only train() and the _value_aux file use the extra heads.
        self.aux_route_target = bool(aux_targets and aux_route_target)
        if aux_targets:
            self.value_full = create_mali_ba_value_network(observation_shape, num_players,
                                                           aux_heads=True,
                                                           route_head=self.aux_route_target)
            self.value_model = value_only_view(self.value_full)
        else:
            self.value_full = None
            self.value_model = create_mali_ba_value_network(observation_shape, num_players)
        self.aux_win_type_weight = aux_win_type_weight
        self.aux_moves_left_weight = aux_moves_left_weight
        self.aux_route_weight = aux_route_weight
        # Train the policy over each position's legal moves only (see train()).
        self.policy_legal_mask = policy_legal_mask
        self._obs_shape = observation_shape
        
        # Create two separate optimizers
        self.policy_optimizer = tf.keras.optimizers.Adam(learning_rate=learning_rate)
        self.value_optimizer = tf.keras.optimizers.Adam(learning_rate=learning_rate)
        
        self.num_players = num_players

    def _load_aux_other_layout(self, aux_path):
        """Load a _value_aux file saved with the route head on when it is now off, or
        off when it is now on (e.g. a checkpoint from before the route head existed).

        Builds a network of the file's layout, loads the file into it, and copies every
        layer except the route head's into value_full, in order. A route head only in
        value_full stays randomly initialised. Layer names can't be matched: unnamed
        layers get session-dependent names. Returns False, leaving value_full
        untouched, if anything doesn't fit.
        """
        try:
            other = create_mali_ba_value_network(self._obs_shape, self.num_players,
                                                 aux_heads=True,
                                                 route_head=not self.aux_route_target)
            other.load_weights(aux_path)
            target = [l for l in self.value_full.layers if not l.name.startswith('aux_route')]
            source = [l for l in other.layers if not l.name.startswith('aux_route')]
            if len(target) != len(source):
                return False
            for t, s in zip(target, source):
                tw, sw = t.get_weights(), s.get_weights()
                if len(tw) != len(sw) or any(a.shape != b.shape for a, b in zip(tw, sw)):
                    return False
            initial = self.value_full.get_weights()
            try:
                for t, s in zip(target, source):
                    t.set_weights(s.get_weights())
            except Exception:
                self.value_full.set_weights(initial)
                return False
            return True
        except Exception:
            return False

    def save_model(self, path):
        """Saves the policy and value model weights to separate files."""
        try:
            # Ensure the directory exists before trying to save
            save_dir = os.path.dirname(path)
            if save_dir and not os.path.exists(save_dir):
                log(LogLevel.INFO, f"Agent: Creating directory for model saving: {save_dir}")
                os.makedirs(save_dir)

            policy_path = path.replace("weights.h5", "_policy.weights.h5")
            value_path = path.replace("weights.h5", "_value.weights.h5")

            log(LogLevel.INFO, f"Agent: Saving policy model weights to {policy_path}")
            self.policy_model.save_weights(policy_path)
            
            log(LogLevel.INFO, f"Agent: Saving value model weights to {value_path}")
            self.value_model.save_weights(value_path)
            if self.value_full is not None:
                # Value path plus the aux heads, so a resumed run keeps them trained.
                # The _value file above stays loadable by the plain network.
                self.value_full.save_weights(path.replace("weights.h5", "_value_aux.weights.h5"))
            
            log(LogLevel.INFO, "Agent: Model weights saved successfully.")
            
        except Exception as e:
            log(LogLevel.ERROR, f"Agent: An unexpected error occurred during model saving to path '{path}': {e}")
            import traceback
            log(LogLevel.ERROR, f"Agent: Full traceback: {traceback.format_exc()}")

    def load_model(self, path):
        """Load the policy and value heads independently.

        Returns the list of heads actually loaded, e.g. ["policy", "value"] or
        ["policy"].

        A missing file for one head is deliberately not an error. Dropping only the
        value head is a real workflow: when the value-target definition changes (for
        instance gamma 0.997 -> 1.0) the old value head is calibrated to targets that
        no longer exist, while the policy head is unaffected because policy targets
        are MCTS visit counts and carry no discounting.

        Previously this loaded both unconditionally, so a policy-only checkpoint
        raised FileNotFoundError after the policy had already been loaded. The
        weights survived by load-order luck, but the caller reported "Starting from
        scratch", which was untrue and actively misleading.
        """
        policy_path = path.replace("weights.h5", "_policy.weights.h5")
        value_path = path.replace("weights.h5", "_value.weights.h5")
        aux_path = path.replace("weights.h5", "_value_aux.weights.h5")
        loaded = []
        if self.value_full is not None and os.path.exists(aux_path):
            # Value path and aux heads together. Falls back to the plain value file
            # below (aux heads freshly initialised) if this one does not fit.
            initial = self.value_full.get_weights()
            try:
                self.value_full.load_weights(aux_path)
                log(LogLevel.INFO, f"Agent: loaded value network with aux heads from {aux_path}")
                value_path = None
            except ValueError as e:
                self.value_full.set_weights(initial)
                if self._load_aux_other_layout(aux_path):
                    log(LogLevel.INFO, f"Agent: loaded value network and win-type / moves-left "
                                       f"heads from {aux_path}, saved "
                                       f"{'without' if self.aux_route_target else 'with'} the route "
                                       f"head" + ("; the route head starts from random "
                                                  "initialisation." if self.aux_route_target else "."))
                    value_path = None
                else:
                    log(LogLevel.WARN, f"Agent: aux value weights at {aux_path} do not fit "
                                       f"({str(e)[:200]}); loading the plain value file instead.")
        heads = [("policy", policy_path, self.policy_model)]
        if value_path is None:
            loaded.append("value")
        else:
            heads.append(("value", value_path, self.value_model))
            if self.value_full is not None:
                log(LogLevel.INFO, "Agent: aux heads start from random initialisation.")
        for name, file_path, model in heads:
            if os.path.exists(file_path):
                # A file saved by a different architecture (e.g. after a change to
                # the network or the observation planes) is treated like a missing
                # one. Keras can load the matching layers before raising,
                # so restore the initial weights rather than keep a half-loaded head.
                initial = model.get_weights()
                try:
                    model.load_weights(file_path)
                    loaded.append(name)
                except ValueError as e:
                    model.set_weights(initial)
                    log(LogLevel.WARN,
                        f"Agent: {name} weights at {file_path} do not fit the current "
                        f"{name} network ({str(e)[:200]}); leaving the {name} head at its "
                        f"initial random values.")
            else:
                log(LogLevel.WARN,
                    f"Agent: no {name} weights at {file_path}; leaving the {name} head "
                    f"at its initial random values.")
        return loaded

    
    def train(self, replay_buffer, batch_size):
        if len(replay_buffer) < batch_size:
            return None

        try:
            samples = replay_buffer.sample(batch_size)
            observations, policy_targets, value_data_list = zip(*samples)

            # --- Data Preparation ---
            observations_flat = np.array(observations)
            target_shape_3d = self.policy_model.input_shape[1:]
            observations_reshaped = observations_flat.reshape((-1, *target_shape_3d))

            policy_targets = np.array(policy_targets)

            # Playout-cap randomization stores fast-search moves with an all-zero
            # policy target: their visit counts come from too few simulations to
            # be a usable target, but the value target (from the game outcome) is
            # just as valid as any other move's. Those rows train the value head
            # only and are masked out of the policy loss below.
            policy_mask = policy_targets.sum(axis=1) > 0.5
            n_policy_rows = int(np.count_nonzero(policy_mask))

            full_value_targets = np.zeros((batch_size, self.num_players))
            # Aux targets ride as an optional 4th item: (win_type_index, moves_left_frac).
            # Entries from before aux targets existed have none and are masked out.
            aux_mask = np.zeros(batch_size, dtype=bool)
            aux_win_type = np.zeros(batch_size, dtype=np.int32)
            aux_moves_left = np.zeros((batch_size, 1), dtype=np.float32)
            # Optional 3rd aux item: Timbuktu route distance per player (route_features.py).
            # Entries from before it existed, or from workers without it, are masked out.
            route_mask = np.zeros(batch_size, dtype=bool)
            aux_route = np.zeros((batch_size, self.num_players), dtype=np.float32)
            for i, vd in enumerate(value_data_list):
                if i >= batch_size: break
                all_discounted_returns = vd[2]
                for p in range(self.num_players):
                    if p < len(all_discounted_returns):
                        full_value_targets[i, p] = all_discounted_returns[p]
                if len(vd) > 3 and vd[3] is not None:
                    aux_mask[i] = True
                    aux_win_type[i] = int(vd[3][0])
                    aux_moves_left[i, 0] = float(vd[3][1])
                    if len(vd[3]) > 2 and vd[3][2] is not None and len(vd[3][2]) == self.num_players:
                        route_mask[i] = True
                        aux_route[i] = vd[3][2]
            n_aux_rows = int(np.count_nonzero(aux_mask))
            n_route_rows = int(np.count_nonzero(route_mask)) if self.aux_route_target else 0
            
            # --- Input Sanity Checks ---
            if np.any(np.isnan(observations_reshaped)) or np.any(np.isinf(observations_reshaped)):
                log(LogLevel.ERROR, "Trainer: NaN/Inf detected in observation data. Skipping batch.")
                return None
            if np.any(np.isnan(policy_targets)) or np.any(np.isinf(policy_targets)):
                log(LogLevel.ERROR, "Trainer: NaN/Inf detected in policy target data. Skipping batch.")
                return None
            if np.any(np.isnan(full_value_targets)) or np.any(np.isinf(full_value_targets)):
                log(LogLevel.ERROR, "Trainer: NaN/Inf detected in value target data. Skipping batch.")
                return None

            # --- Policy Model Training Step (recorded-policy rows only) ---
            predicted_policy = None
            if n_policy_rows == 0:
                # Every row in this batch was a fast search. Nothing to learn for
                # the policy head; the value step below still runs on all rows.
                log(LogLevel.WARN, "Trainer: batch has no recorded policy targets; "
                                   "skipping policy step.")
                policy_loss = tf.constant(0.0)
            else:
                _t = policy_targets[policy_mask].astype(np.float32)
                # A target entry above zero marks a legal move: visited moves carry their
                # visit share, and the actor marks unvisited legal moves with
                # POLICY_LEGAL_MARK. Entries recorded before the mark existed only show
                # their visited moves, nearly the same set at our search sizes.
                _legal = (_t > 0).astype(np.float32)
                with tf.GradientTape() as tape:
                    predicted_policy = self.policy_model(observations_reshaped[policy_mask], training=True)
                    if self.policy_legal_mask:
                        # Softmax restricted to the legal moves: probability the network
                        # puts on illegal actions no longer counts, so learning goes into
                        # ranking legal moves. Play is unaffected: the search already
                        # rescales the prior over the legal moves.
                        _pm = predicted_policy * _legal
                        _pm = _pm / (tf.reduce_sum(_pm, axis=1, keepdims=True) + 1e-12)
                        policy_loss = tf.keras.losses.CategoricalCrossentropy()(_t, _pm)
                    else:
                        policy_loss = tf.keras.losses.CategoricalCrossentropy()(_t, predicted_policy)

                if tf.math.is_nan(policy_loss) or tf.math.is_inf(policy_loss):
                    log(LogLevel.ERROR, f"Trainer: Invalid policy loss detected: {policy_loss}. Skipping batch.")
                    return None

                policy_grads = tape.gradient(policy_loss, self.policy_model.trainable_variables)
                if any(g is None for g in policy_grads):
                    log(LogLevel.ERROR, "Trainer: None gradients detected for policy model. Skipping batch.")
                    return None
                self.policy_optimizer.apply_gradients(zip(policy_grads, self.policy_model.trainable_variables))

                # How well the policy fits its targets, in terms that compare across runs.
                # Cross-entropy can't fall below the targets' own entropy (how undecided
                # the search was), so the GAP is the part training can still remove.
                _p = predicted_policy.numpy().astype(np.float64)
                _tt = _t.astype(np.float64)
                _lm = _legal.astype(np.float64)
                _on = (_p * _lm).sum(axis=1)
                _pn = (_p * _lm) / np.maximum(_on, 1e-12)[:, None]
                with np.errstate(divide='ignore', invalid='ignore'):
                    _h = -np.where(_tt > 0, _tt * np.log(np.where(_tt > 0, _tt, 1.0)), 0.0).sum(axis=1)
                    _ce_legal = -(_tt * np.log(np.maximum(_pn, 1e-12))).sum(axis=1)
                    _ce_all = -(_tt * np.log(np.maximum(_p, 1e-12))).sum(axis=1)
                log(LogLevel.INFO,
                    f"Training: Policy fit: target entropy {_h.mean():.3f}, CE over legal moves "
                    f"{_ce_legal.mean():.3f} (gap {(_ce_legal - _h).mean():.3f}), CE over all actions "
                    f"{_ce_all.mean():.3f}, probability off the legal moves {100 * (1 - _on.mean()):.1f}%, "
                    f"masked loss {'on' if self.policy_legal_mask else 'off'}, rows {n_policy_rows}")
            
            # --- Value Model Training Step ---
            value_net = self.value_full if self.value_full is not None else self.value_model
            aux_type_loss = aux_moves_loss = aux_route_loss = None
            with tf.GradientTape() as tape:
                if self.value_full is not None and self.aux_route_target:
                    predicted_value, pred_win_type, pred_moves_left, pred_route = value_net(
                        observations_reshaped, training=True)
                elif self.value_full is not None:
                    predicted_value, pred_win_type, pred_moves_left = value_net(
                        observations_reshaped, training=True)
                else:
                    predicted_value = value_net(observations_reshaped, training=True)
                value_loss = tf.keras.losses.MeanSquaredError()(full_value_targets, predicted_value)
                # Include any regularization terms the value network declares (none at
                # present); a Keras regularizer is otherwise ignored by this custom loop.
                # value_loss itself stays plain MSE so logged losses remain comparable.
                value_objective = (value_loss + tf.add_n(value_net.losses)
                                   if value_net.losses else value_loss)
                if self.value_full is not None and n_aux_rows > 0:
                    aux_type_loss = tf.keras.losses.SparseCategoricalCrossentropy()(
                        aux_win_type[aux_mask], tf.boolean_mask(pred_win_type, aux_mask))
                    aux_moves_loss = tf.keras.losses.MeanSquaredError()(
                        aux_moves_left[aux_mask], tf.boolean_mask(pred_moves_left, aux_mask))
                    value_objective = (value_objective
                                       + self.aux_win_type_weight * aux_type_loss
                                       + self.aux_moves_left_weight * aux_moves_loss)
                if self.value_full is not None and n_route_rows > 0:
                    aux_route_loss = tf.keras.losses.MeanSquaredError()(
                        aux_route[route_mask], tf.boolean_mask(pred_route, route_mask))
                    value_objective = value_objective + self.aux_route_weight * aux_route_loss

            # DEBUG =====================================================================
            log(LogLevel.INFO, f"Training: Observation range: min={np.min(observations_reshaped):.6f}, max={np.max(observations_reshaped):.6f}")
            log(LogLevel.INFO, f"Training: Observation mean={np.mean(observations_reshaped):.6f}, std={np.std(observations_reshaped):.6f}")
            log(LogLevel.INFO, f"Training: Policy rows used: {n_policy_rows}/{len(policy_targets)} "
                               f"(rest are value-only fast-search samples)")
            if n_policy_rows > 0:
                log(LogLevel.INFO, f"Training: Policy target range: min={np.min(policy_targets[policy_mask]):.6f}, max={np.max(policy_targets[policy_mask]):.6f}")
                log(LogLevel.INFO, f"Training: Policy target sum per sample: {np.sum(policy_targets[policy_mask], axis=1)[:5]}")  # Should be 1.0 for each
            # END DEBUG =====================================================================

            if tf.math.is_nan(value_loss) or tf.math.is_inf(value_loss):
                log(LogLevel.ERROR, f"Trainer: Invalid value loss detected: {value_loss}. Skipping batch.")
                return None

            value_grads = tape.gradient(value_objective, value_net.trainable_variables)
            if self.value_full is not None:
                # An aux head with no rows in this batch is not in the loss, so its
                # gradients are None. Without this, the check below skipped the whole
                # value step (2026-10-06, D009's first batches came from a buffer with no
                # aux targets; the route head likewise until labelled games arrive).
                # Zero gradients leave such a head as it is.
                value_grads = [tf.zeros_like(v) if g is None else g
                               for g, v in zip(value_grads, value_net.trainable_variables)]
            if any(g is None for g in value_grads):
                log(LogLevel.ERROR, "Trainer: None gradients detected for value model. Skipping batch.")
                return None
            self.value_optimizer.apply_gradients(zip(value_grads, value_net.trainable_variables))
            if aux_type_loss is not None:
                _types = aux_win_type[aux_mask]
                _acc = float(np.mean(np.argmax(tf.boolean_mask(pred_win_type, aux_mask).numpy(), axis=1)
                                     == _types))
                # Accuracy of always guessing this batch's most common ending: most rows
                # are timeouts, so raw accuracy alone flatters the head.
                _base = float(np.bincount(_types, minlength=3).max() / len(_types))
                log(LogLevel.INFO,
                    f"Training: Aux losses: win_type CE={aux_type_loss.numpy():.4f} "
                    f"(acc {_acc:.2f}, always-majority {_base:.2f}), "
                    f"moves_left MSE={aux_moves_loss.numpy():.4f}, rows {n_aux_rows}/{batch_size}")
            if aux_route_loss is not None:
                _rt = aux_route[route_mask]
                # Baseline: always predicting this batch's mean distance.
                _rbase = float(np.mean((_rt - _rt.mean()) ** 2))
                _rmae = float(np.mean(np.abs(tf.boolean_mask(pred_route, route_mask).numpy() - _rt)))
                log(LogLevel.INFO,
                    f"Training: Aux route: MSE={aux_route_loss.numpy():.4f} "
                    f"(always-mean {_rbase:.4f}), mean abs error {10 * _rmae:.2f} build steps, "
                    f"rows {n_route_rows}/{batch_size}")

            # --- Logging and Return ---
            total_loss = policy_loss + value_loss
            log(LogLevel.INFO, f"Training: Total Loss={total_loss.numpy():.4f} (Policy={policy_loss.numpy():.4f}, Value={value_loss.numpy():.4f})")
            
            # DEBUG ==================================================================
            log(LogLevel.INFO, f"Training: Gradient norms: {[tf.norm(g).numpy() for g in value_grads[:3]]}")
            if predicted_policy is not None:
                log(LogLevel.INFO, f"Training: Policy output sample: {predicted_policy[0][:10].numpy()}")
            log(LogLevel.INFO, f"Training: Value output sample: {predicted_value[0].numpy()}")
            log(LogLevel.INFO, f"Training: Total loss: {total_loss.numpy():.6f}, Policy loss: {policy_loss.numpy():.6f}, Value loss: {value_loss.numpy():.6f}")
            # END DEBUG ==================================================================
            
            return total_loss.numpy()

        except Exception as e:
            log(LogLevel.ERROR, f"Trainer: An unexpected error occurred during training: {e}")
            import traceback
            log(LogLevel.ERROR, f"Trainer: Full traceback: {traceback.format_exc()}")
            return None


def _get_shared_infer_fn(policy_model, value_model, obs_shape):
    """Return a traced tf.function that runs the policy and value nets in one call.

    Two reasons this exists:
      * A fixed input_signature stops TF from re-tracing and skips the eager
        dispatch that dominates batch-1 CPU inference for nets this small --
        the graph call is several times cheaper than `model(x, training=False)`.
      * Running both nets inside one traced function removes a second
        Python -> TF round trip per evaluated state.

    The traced function is cached on the policy model, not on the evaluator:
    AlphaZeroEvaluator is rebuilt for every game while the models live for the
    whole actor process, and tracing costs about a second. This stays correct
    across weight refreshes because `set_weights()` assigns into the existing
    variables rather than replacing them, so the traced graph always reads the
    current weights.
    """
    fn = getattr(policy_model, '_mali_ba_infer_fn', None)
    if fn is not None:
        return fn

    spec = tf.TensorSpec(shape=(1, *obs_shape), dtype=tf.float32)

    @tf.function(input_signature=[spec])
    def _infer(obs_batch):
        return (policy_model(obs_batch, training=False),
                value_model(obs_batch, training=False))

    policy_model._mali_ba_infer_fn = _infer
    return _infer


class AlphaZeroEvaluator:
    """An evaluator for MCTS that uses a trained neural network.

    prior() and evaluate() are served from a single cached forward pass per
    state. MCTS reaches a leaf and calls evaluate() on it, then only calls
    prior() on a later simulation that descends through that node again (see
    mcts.py _apply_tree_policy / mcts_search), so an uncached evaluator pays
    two full inferences for every node it expands. The cache also absorbs
    repeated descents and transpositions within a single search.

    The C++ heuristic prior is still computed lazily, in prior() only. Most
    leaves are evaluated once and never expanded, so folding it into the shared
    forward pass would add work rather than save it.
    """

    def __init__(self, game, policy_model, value_model, heuristic_guidance_weight=0.40,
                 cache_size=8192, client=None, blend_normalized=False, seat_relabel=False,
                 mover_relative=False, end_search=False, points_weight=0.0):
        self._game = game
        # end_search: value triggered endings from the scores, and make sure the search
        # tries the best game-ending move at the root (see END_SCORE_MODEL). Needs
        # set_search_root() before each search for the second part.
        self._end_search = bool(end_search)
        self._loss_return = (float(game.get_training_parameters().loss_penalty)
                             if self._end_search or points_weight else 0.0)
        # points_weight: share of a position's value taken from the current scores
        # (points_values), the rest from the network. 0 = network only.
        if not 0.0 <= points_weight <= 1.0:
            raise ValueError(f"points_weight must be between 0 and 1, not {points_weight}")
        self._points_weight = float(points_weight)
        self._setup_moves = _count_setup_moves(game) if self._points_weight else 0
        self._root_key = None
        self._root_end_move = None
        # mover_relative (training mode, ini mover_relative_obs; see MoverRelative): the
        # network was trained on positions shown from the player to move's point of view.
        # It is searched with ONE view per search: the searching player (the mover at
        # the root) as player 0 for every node of the tree, set by set_relabel_seat()
        # before each search -- the same frame as seat_relabel. At the root that is
        # exactly the training frame.
        #
        # Until 2026-10-16 each node was shown from ITS OWN mover's point of view. That
        # puts the searching player in a different slot at different depths, and any
        # slot-dependent error in the value (D031: about +-0.05, against a typical value
        # gap between moves of ~0.02) gets mixed across depths and swamps the search:
        # D031 searched that way scored 0.065 against D028; searched with one view per
        # search, 0.362 [0.321, 0.406] (71/76/32 of 167 from seats 0/1/2).
        self._mover_relative = bool(mover_relative)
        # seat_relabel (2026-10-15, diagnostic): show the network every position with the
        # seat set by set_relabel_seat() (the searching agent's own seat, set at the root)
        # as player 0, the next seat as player 1, ... (turn order kept), and map its value
        # outputs back. One shift for the whole search keeps every evaluation in the tree
        # in the same frame. The observation is absolute (per-seat planes and seat-to-move
        # planes), so a network can learn seat-specific play; this asks how it would play
        # a seat using what it learned as player 0.
        #
        # A first version shifted each position by its own player to move. Within one tree
        # that put the searching agent in different slots at different nodes, and D028
        # relabelled that way lost from every seat (11 of 476 decided games, 2026-10-15),
        # including seat 0, where its own nodes were unchanged.
        self._seat_relabel = None
        # None = not set yet: a mover_relative search must call set_relabel_seat first.
        self._relabel_shift = None if mover_relative else 0
        if seat_relabel or mover_relative:
            self._seat_relabel = _seat_relabel_plane_maps(
                game.observation_tensor_shape()[0], game.num_players())
        # blend_normalized: rescale the network's policy over the legal moves BEFORE
        # mixing in the heuristic. Off (the original behaviour), the mix happens over
        # all actions and the result is rescaled afterwards; since the network puts
        # much of its probability on illegal moves (~49% for D019, 2026-10-11), the
        # heuristic's effective share is then well above heuristic_guidance_weight
        # (0.20 acts like ~0.33, 0.35 like ~0.51) and drifts with that illegal share.
        self.blend_normalized = blend_normalized
        self._policy_model = policy_model
        self._value_model = value_model
        self._shape = game.observation_tensor_shape()
        self._num_actions = game.num_distinct_actions()
        self.heuristic_guidance_weight = heuristic_guidance_weight
        # When an InferenceClient is supplied, forward passes go to the batched GPU
        # inference server instead of running here. Actors run TF single-threaded
        # (OMP_NUM_THREADS=1), where one batch-1 pass through both nets costs ~37ms
        # and is essentially the whole cost of self-play; the same nets batched on
        # the GPU measured ~6.9x more evaluations per second.
        self._client = client
        self._infer = (None if client is not None
                       else _get_shared_infer_fn(policy_model, value_model, self._shape))

        # state.observation_tensor() marshals a std::vector<float> into a Python
        # list (pybind11 list_caster), which np.asarray then walks element by
        # element -- 21,375 Python float objects per call. A py-spy profile of a
        # live actor put ~27% of samples in that conversion
        # (PyArray_DiscoverDTypeAndShape_Recursive / FLOAT_setitem / list_caster).
        #
        # The Observation API has C++ write straight into a numpy buffer instead.
        # Measured on a real late-game position: 0.876 ms -> 0.045 ms (19.5x),
        # values identical. Falls back to the old path if unavailable, since this
        # depends on the game exposing an observer.
        self._obs_helper = None
        try:
            from open_spiel.python.observation import make_observation
            _h = make_observation(game)
            if _h is not None and getattr(_h, 'tensor', None) is not None:
                self._obs_helper = _h
        except Exception:
            self._obs_helper = None
        # key -> [value_vector, raw_nn_policy or None, mixed legal prior or None]
        self._cache = collections.OrderedDict()
        self._cache_size = cache_size
        self.cache_hits = 0
        self.cache_misses = 0

    def cache_stats(self):
        """Returns (hits, misses, hit_rate) since construction."""
        total = self.cache_hits + self.cache_misses
        return self.cache_hits, self.cache_misses, (self.cache_hits / total) if total else 0.0

    def clear_cache(self):
        self._cache.clear()

    def _entry(self, state):
        """Fetch or compute the cache entry for a state: [value, raw_policy, prior]."""
        if self._relabel_shift is None:
            raise RuntimeError("AlphaZeroEvaluator(mover_relative=True): call "
                               "set_relabel_seat(searching player) before each search")
        key = tuple(state.history())
        if self._relabel_shift:
            key = (self._relabel_shift,) + key
        entry = self._cache.get(key)
        if entry is not None:
            self._cache.move_to_end(key)
            self.cache_hits += 1
            return entry

        self.cache_misses += 1
        _cp = state.current_player()
        _shift = self._relabel_shift
        _relabel = self._seat_relabel is not None and _shift > 0
        if self._client is not None:
            # Server path: hand the flat observation straight over shared memory.
            if self._obs_helper is not None and _cp >= 0:
                self._obs_helper.set_from(state, _cp)
                flat = self._obs_helper.tensor
            else:
                flat = np.asarray(state.observation_tensor(), dtype=np.float32)
            if _relabel:
                flat = self._relabel_obs(flat, _shift)
            pol, val = self._client.infer(flat)
            if _relabel:
                val = self._unlabel_value(val, _shift)
            entry = [val, pol, None]
            self._cache[key] = entry
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
            return entry

        if self._obs_helper is not None and _cp >= 0:
            # set_from needs a real player; at a chance node fall through to the
            # plain call, which matches the previous behaviour exactly.
            self._obs_helper.set_from(state, _cp)
            obs = np.asarray(self._obs_helper.tensor, dtype=np.float32)
        else:
            obs = np.asarray(state.observation_tensor(), dtype=np.float32)
        if _relabel:
            obs = self._relabel_obs(obs, _shift)
        policy_t, value_t = self._infer(obs.reshape((1, *self._shape)))
        val = value_t[0].numpy()
        if _relabel:
            val = self._unlabel_value(val, _shift)
        entry = [val, policy_t[0].numpy(), None]

        self._cache[key] = entry
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return entry

    def set_relabel_seat(self, seat):
        """The seat shown as player 0 for the coming search (the searching player's own
        seat). Required before each search with mover_relative; used by seat_relabel;
        no effect otherwise."""
        if self._seat_relabel is not None and seat >= 0:
            self._relabel_shift = int(seat)

    def set_search_root(self, state):
        """The position about to be searched: finds its best game-ending move, whose prior
        is then raised to END_MOVE_PRIOR. Does nothing unless end_search is on."""
        if not self._end_search:
            return
        self._root_key = tuple(state.history())
        self._root_end_move = self._best_end_move(state)

    def _best_end_move(self, state):
        """The legal move that ends the game with the best expected return for the player
        to move, or None if no move ends it (or the end is already triggered)."""
        me = state.current_player()
        if (me < 0 or state.is_terminal() or
                pyspiel.mali_ba.downcast_state(state).get_game_end_triggering_player() >= 0):
            return None
        best, best_value = None, -np.inf
        for action in state.legal_actions():
            child = state.clone()
            child.apply_action(action)
            if pyspiel.mali_ba.downcast_state(child).get_game_end_triggering_player() < 0:
                continue
            values = (child.returns() if child.is_terminal()
                      else triggered_end_values(child, self._loss_return))
            if values is not None and values[me] > best_value:
                best, best_value = action, values[me]
        return best

    def _relabel_obs(self, flat, cp):
        """Observation with seat cp shown as player 0 (see seat_relabel)."""
        planes = np.asarray(flat, dtype=np.float32).reshape(self._shape[0], -1)
        return planes[self._seat_relabel[cp]].reshape(-1)

    def _unlabel_value(self, val, cp):
        """Value outputs in relabelled slots -> real players: player p is slot (p - cp) % n."""
        val = np.asarray(val)
        n = len(val)
        return val[[(p - cp) % n for p in range(n)]]

    def evaluate(self, state):
        if state.is_terminal():
            return np.array(state.returns(), dtype=np.float32)
        if self._end_search:
            values = triggered_end_values(state, self._loss_return)
            if values is not None:
                return values
        entry = self._entry(state)
        w = self._points_weight
        if not w or state.current_player() < 0:
            return entry[0]
        if len(entry) == 3:   # not worked out yet for this position
            points = points_values(state, len(state.history()) - self._setup_moves,
                                   self._loss_return)
            entry.append(((1.0 - w) * np.asarray(entry[0]) + w * points).astype(np.float32))
        return entry[3]

    def prior(self, state):
        """Prior for the search: base_prior(), with the best game-ending move at the
        search root raised to END_MOVE_PRIOR when end_search is on."""
        legal_policy = self.base_prior(state)
        move = self._root_end_move
        if move is None or tuple(state.history()) != self._root_key:
            return legal_policy
        p = dict(legal_policy)[move]
        if p >= END_MOVE_PRIOR:
            return legal_policy
        scale = (1.0 - END_MOVE_PRIOR) / (1.0 - p)
        return [(a, END_MOVE_PRIOR if a == move else q * scale) for a, q in legal_policy]

    def base_prior(self, state):
        """The network's policy over the legal moves, mixed with the heuristic's."""
        if state.is_terminal():
            return []

        legal_actions = state.legal_actions()
        if not legal_actions:
            return []

        entry = self._entry(state)
        if entry[2] is not None:
            # Copy: MCTS shuffles the returned list in place (mcts.py), and this
            # one is shared with every later visit to the same node.
            return list(entry[2])

        policy_full = entry[1]

        # --- Mix the network policy with the C++ heuristic prior ---
        # final_policy = (1 - w) * P_nn + w * P_heuristic
        w = self.heuristic_guidance_weight
        if self.blend_normalized:
            _legal_sum = float(sum(policy_full[a] for a in legal_actions))
            if _legal_sum > 0:
                policy_full = policy_full / _legal_sum
        if w > 0.0:
            mali_ba_state = pyspiel.mali_ba.downcast_state(state)
            action_weights_map = mali_ba_state.get_heuristic_action_weights()
            total_weight = sum(action_weights_map.values())
            if total_weight > 0:
                policy_heuristic_full = np.zeros(self._num_actions, dtype=np.float32)
                for act, weight in action_weights_map.items():
                    policy_heuristic_full[act] = weight / total_weight
                policy_full = (1.0 - w) * policy_full + w * policy_heuristic_full

        legal_policy = [(action, policy_full[action]) for action in legal_actions]
        total_prob = sum(p for _, p in legal_policy)
        if total_prob > 0:
            legal_policy = [(action, p / total_prob) for action, p in legal_policy]
        else:
            # Fallback to uniform if all mixed probabilities are zero
            uniform_prob = 1.0 / len(legal_actions)
            legal_policy = [(action, uniform_prob) for action in legal_actions]

        # Keep only the mixed legal prior. The full-width NN vector is no longer
        # needed for this state and is what would dominate cache memory.
        entry[1] = None
        entry[2] = legal_policy
        return list(legal_policy)


# End-of-game search (2026-12-31, ini search_end_of_game). Self-play passed up winning
# Timbuktu finishes: with a 20+ point lead and the finish on offer, E001-011 took another
# move in 68 test positions and won 50% of those games; made to finish, it won 91%. The
# policy gave the finishing routes ~1%, so a 300-sim search mostly never tried one, and
# the observation does not show that the end has been triggered, so the value did not move.
#
# Once the end is triggered each other player has one turn left and the score leader
# wins, so the scores say more than the network: squared error of the predicted returns
# 0.112 against 0.395 with two turns to go, 0.060 against 0.389 with one (held-out half of
# 717 E001-011 games). Chance of winning = softmax((score + bonus if the player still
# has a turn) / scale), by number of turns to go. Fitted with end_game_last_turn_each on
# and the 0.9E01 rules; refit if scoring or the ending rule changes.
END_SCORE_MODEL = {1: (3.5, 11.3), 2: (5.2, 9.6)}   # turns to go: (scale, bonus), points
END_MOVE_PRIOR = 0.25   # least prior share of the best game-ending move at the root
_SCORE_TOTAL = re.compile(r"TOTAL:\s+(-?\d+(?:\.\d+)?)")


def triggered_end_values(state, loss_return):
    """Expected returns per player once the end of the game has been triggered, from the
    current scores; None if it hasn't been (or at a chance node). A win returns 1."""
    ms = pyspiel.mali_ba.downcast_state(state)
    trigger, mover = ms.get_game_end_triggering_player(), state.current_player()
    if trigger < 0 or mover < 0:
        return None
    n = state.num_players()
    to_go = (trigger - mover) % n
    if to_go == 0:
        return None
    scale, bonus = END_SCORE_MODEL[min(to_go, max(END_SCORE_MODEL))]
    z = _scores(ms, n)
    for k in range(to_go):
        z[(mover + k) % n] += bonus
    z = np.exp((z - z.max()) / scale)
    return (loss_return + (1.0 - loss_return) * z / z.sum()).astype(np.float32)


# Value from the points (2027-01-01, ini search_points_weight). In E001-013 the player
# leading on points went on to win more often than the value head's favourite (70% against
# 62% of decided games, same positions). Expected return of player i =
#     loss + A * softmax(scores / scale)[i],
#     scale = exp(a0 + a1*t),  A = b0 + b1*t + b2*t^2,  t = moves played / 500
# A lead means more the later it is: scale 235 points at the start, 40 at move 250, 7 at
# move 500. A covers games that reach the move limit, where the leader gets only 0.1.
# Fitted on 1,200 E001-013 games. Squared error on games left out of the fit, from move
# 200 on: 0.202, network 0.294, 70/30 mix of the two 0.204. Refit if the scoring, the
# ending rules, the returns or the move limit change.
POINTS_SCALE = (5.462, -3.533)
POINTS_RANGE = (1.259, -0.095, -0.377)


def _count_setup_moves(game):
    """Entries in a state's history before the first move of the main phase."""
    state = game.new_initial_state()
    play = pyspiel.mali_ba.Phase.PLAY
    while (state.is_chance_node()
           or pyspiel.mali_ba.downcast_state(state).current_phase() != play):
        state.apply_action(state.chance_outcomes()[0][0] if state.is_chance_node()
                           else state.legal_actions()[0])
    return len(state.history())


def _scores(mali_ba_state, n):
    z = np.array([float(x) for x in
                  _SCORE_TOTAL.findall(mali_ba_state.get_score_breakdown_string())])
    if len(z) != n:
        raise RuntimeError("could not read the scores from get_score_breakdown_string()")
    return z


def points_values(state, moves_played, loss_return):
    """Expected returns per player from the current scores and how far on the game is."""
    t = moves_played / 500.0
    z = _scores(pyspiel.mali_ba.downcast_state(state), state.num_players())
    p = np.exp((z - z.max()) / np.exp(POINTS_SCALE[0] + POINTS_SCALE[1] * t))
    spread = min(1.0 - loss_return, max(0.3, POINTS_RANGE[0] + POINTS_RANGE[1] * t
                                        + POINTS_RANGE[2] * t * t))
    return loss_return + spread * p / p.sum()


# ** Accept num_players to build the correct output shape **
def create_mali_ba_policy_network(observation_shape, num_actions):
    """Creates the policy network."""
    inputs = layers.Input(shape=observation_shape)
    # --- Axis order fix (2026-09-27) ---
    # observation_tensor_shape() is (planes, height, width), but Keras defaults to
    # channels_last and so reads the LAST axis as the feature count. Fed raw, the
    # stem kernel was (3, 3, 15, 128): board WIDTH used as channels, and each 3x3
    # kernel spanning 3 adjacent PLANE indices x 3 board columns -- treating
    # unrelated feature planes as spatially adjacent and the two board axes
    # asymmetrically. Permute to (height, width, planes) so convolutions run over
    # the board. The declared input shape is unchanged, so the evaluator, the
    # inference server and the trainer all keep passing observations as before, and
    # the replay buffer stays valid. Existing weights do NOT load: the stem kernel
    # becomes (3, 3, num_planes, 128).
    x = layers.Permute((2, 3, 1))(inputs)
    # Use a slightly simpler body for the policy net
    x = layers.Conv2D(128, 3, padding='same')(x)
    x = layers.BatchNormalization()(x)
    x = layers.Activation('relu')(x)
    for _ in range(5): # Fewer residual blocks
        residual = x
        x = layers.Conv2D(128, 3, padding='same')(x)
        x = layers.BatchNormalization()(x)
        x = layers.Activation('relu')(x)
        x = layers.Conv2D(128, 3, padding='same')(x)
        x = layers.BatchNormalization()(x)
        x = layers.add([x, residual])
        x = layers.Activation('relu')(x)
    
    policy_head = layers.Conv2D(4, 1, padding='same')(x)
    policy_head = layers.BatchNormalization()(policy_head)
    policy_head = layers.Activation('relu')(policy_head)
    policy_head = layers.Flatten()(policy_head)
    policy_head = layers.Dense(num_actions, activation='softmax', name='policy')(policy_head)
    
    return models.Model(inputs=inputs, outputs=policy_head)


# Auxiliary "how does the game end" targets (2026-10-06). A game yields one result for
# ~400 positions, so the value head learns slowly. These extra heads, trained only by
# the learner, describe the ending: its type (timeout / Timbuktu / rare goods) and how
# many moves remain. Predicting them pushes the shared trunk to recognise positions
# heading for an early finish. Search, actors and evaluation never see them.
AUX_WIN_TYPES = ('timeout', 'timbuktu', 'rare_goods')

# Value the actor stores in a recorded policy target for a legal move the search
# never visited, so the trainer can tell legal from illegal (target > 0). Small enough
# to leave the target's cross-entropy and entropy unchanged to ~1e-5.
POLICY_LEGAL_MARK = 1e-6


def prune_policy_target(root, uct_c, priors=None):
    """Root visit counts with the unearned visits removed (KataGo policy-target pruning).

    The most-visited child keeps its visits. Every other child keeps only as many as
    its PUCT score justifies against the best child's: the largest count that still
    leaves its score below the best's. The rest came from Dirichlet noise and the
    exploration bonus; they were needed during the search but flatten the target. A
    child left with a single visit is dropped, as in KataGo. Uses the priors the search
    used (noise included) and OpenSpiel's PUCT, Q + c * P * sqrt(N) / (1 + n).

    priors: optional {action: prior} to judge against instead of the children's own
    (e.g. the prior before Dirichlet noise, so visits that only the noise justified are
    removed too).

    Returns {action: visits}. Only the recorded target changes; the move played
    should still come from the raw visit counts.
    """
    children = root.children
    raw = {c.action: c.explore_count for c in children}
    if sum(1 for c in children if c.explore_count > 0) < 2:
        return raw
    best = max(children, key=lambda c: c.explore_count)

    def q(c):
        if c.outcome is not None:
            return c.outcome[c.player]
        return c.total_reward / c.explore_count

    def prior(c):
        return priors.get(c.action, c.prior) if priors is not None else c.prior

    sqrt_n = np.sqrt(root.explore_count)
    best_score = q(best) + uct_c * prior(best) * sqrt_n / (1 + best.explore_count)
    kept = {}
    for c in children:
        n = c.explore_count
        if c is best or n == 0 or c.outcome is not None:
            kept[c.action] = n
            continue
        gap = best_score - q(c)
        if gap <= 0:
            # Its value alone matches the best child's score: every visit was earned.
            kept[c.action] = n
            continue
        # Score stays below best_score while uct_c * P * sqrt(N) / (1 + k) < gap,
        # i.e. for k >= floor(uct_c * P * sqrt(N) / gap).
        k = min(n, int(np.floor(uct_c * prior(c) * sqrt_n / gap)))
        kept[c.action] = 0 if k <= 1 else k
    return kept


class MoverRelative:
    """Mover-relative view of observations and per-player vectors (2026-10-15).

    The game's observation is absolute: per-seat plane blocks and seat-to-move planes,
    with value outputs per seat. Trained on that, a network learns separate play for
    each seat, and once seat 2 fell behind its positions stopped teaching it anything:
    D028 won ~2% from seat 2 natively but 24% when shown seat-2 positions as if it were
    player 0 (40 of 167 games, 2026-10-15). In the mover-relative view the player to
    move is always slot 0, the next player slot 1, and so on (turn order kept), so one
    skill serves every seat. Positions where player 0 moves are unchanged.

    obs(flat, mover)        observation -> mover-relative (a new float32 array)
    to_rel(vec, mover)      per-player vector -> slots: slot k = player (k + mover) % n
    to_abs(vec, mover)      slots -> per-player: player p = slot (p - mover) % n
    """

    def __init__(self, num_planes, num_players):
        self.n = num_players
        self._planes = num_planes
        self._maps = _seat_relabel_plane_maps(num_planes, num_players)
        n_regions = (num_planes - 78 - 32 * num_players) // num_players
        # First seat-to-move plane (one-hot on the absolute seat of the player to move).
        self.seat_base = 77 + num_players * n_regions + 1 + num_players

    def movers(self, X):
        """Player to move in each absolute observation of X (N x planes x H x W),
        from the seat-to-move planes; 0 where none is set."""
        seat = X[:, self.seat_base:self.seat_base + self.n].reshape(len(X), self.n, -1)[:, :, 0]
        return np.where(seat.max(1) > 0, seat.argmax(1), 0)

    def obs_batch(self, X, movers):
        """Mover-relative copy of a batch of absolute observations (N x planes x ...)."""
        out = np.array(X, dtype=np.float32, copy=True)
        for m in range(1, self.n):
            idx = np.where(movers == m)[0]
            if len(idx):
                out[idx] = X[idx][:, self._maps[m]]
        return out

    def to_abs_batch(self, V, movers):
        """Per-slot value rows -> per-player rows, each by its own mover."""
        V = np.asarray(V)
        out = V.copy()
        for m in range(1, self.n):
            idx = np.where(movers == m)[0]
            if len(idx):
                out[idx] = V[idx][:, [(p - m) % self.n for p in range(self.n)]]
        return out

    def obs(self, flat, mover):
        flat = np.asarray(flat, dtype=np.float32)
        if mover is None or mover <= 0:
            return flat
        return flat.reshape(self._planes, -1)[self._maps[mover]].reshape(flat.shape)

    def to_rel(self, vec, mover):
        if mover is None or mover <= 0:
            return list(vec)
        return [vec[(k + mover) % self.n] for k in range(self.n)]

    def to_abs(self, vec, mover):
        vec = np.asarray(vec)
        if mover is None or mover <= 0:
            return vec
        return vec[[(p - mover) % self.n for p in range(self.n)]]


def _seat_relabel_plane_maps(num_planes, num_players):
    """For each player to move cp, src[cp][new_plane] = old_plane, so that
    obs[src[cp]] shows player p in slot (p - cp) % n. Mirrors the plane layout in
    mali_ba_observer.cc (WriteTensor) with the move-count, score, seat and all-goods
    planes on, solving for the number of regions; raises if the plane count does not
    fit that layout."""
    goods = 15
    n = num_players
    fixed = 77 + 1  # planes before the region block, plus the move-count plane
    rest = num_planes - fixed - 2 * n - n * 2 * goods
    if rest <= 0 or rest % n:
        raise ValueError(f"seat_relabel: {num_planes} planes does not fit the expected layout "
                         f"(move-count, score, seat and all-goods planes on)")
    n_regions = rest // n
    region_base = 77
    score_base = region_base + n * n_regions + 1
    seat_base = score_base + n
    goods_base = seat_base + n
    assert goods_base + n * 2 * goods == num_planes
    # (base, planes per player, spacing between players) for every per-seat block.
    blocks = [(b, 1, 1) for b in (0, 15, 20, 27, 32, 37, 42)]   # tokens, posts, centers,
    blocks += [(region_base, n_regions, n_regions),               # goods totals, routes
               (score_base, 1, 1), (seat_base, 1, 1),
               (goods_base, 2 * goods, 2 * goods)]
    maps = []
    for cp in range(n):
        src = np.arange(num_planes)
        for base, size, spacing in blocks:
            for k in range(n):               # slot k shows player (k + cp) % n
                p = (k + cp) % n
                src[base + k * spacing: base + k * spacing + size] = \
                    np.arange(base + p * spacing, base + p * spacing + size)
        maps.append(src)
    return maps


def create_mali_ba_value_network(observation_shape, num_players, aux_heads=False,
                                 route_head=False):
    """Creates the value network.

    With aux_heads=True the model has three outputs: [value, aux_win_type (softmax
    over AUX_WIN_TYPES), aux_moves_left (sigmoid, fraction of max_play_moves)]. The
    value path is built first and is layer-for-layer the aux_heads=False network, so
    value_only_view() of it saves, loads and get_weights()-s exactly like the plain
    network everything else uses.
    """
    inputs = layers.Input(shape=observation_shape)
    # --- Axis order fix (2026-09-27) ---
    # observation_tensor_shape() is (planes, height, width), but Keras defaults to
    # channels_last and so reads the LAST axis as the feature count. Fed raw, the
    # stem kernel was (3, 3, 15, 128): board WIDTH used as channels, and each 3x3
    # kernel spanning 3 adjacent PLANE indices x 3 board columns -- treating
    # unrelated feature planes as spatially adjacent and the two board axes
    # asymmetrically. Permute to (height, width, planes) so convolutions run over
    # the board. The declared input shape is unchanged, so the evaluator, the
    # inference server and the trainer all keep passing observations as before, and
    # the replay buffer stays valid. Existing weights do NOT load: the stem kernel
    # becomes (3, 3, num_planes, 64).
    x = layers.Permute((2, 3, 1))(inputs)
    # Use a slightly simpler body for the value net as well
    x = layers.Conv2D(64, 3, padding='same')(x)
    x = layers.BatchNormalization()(x)
    x = layers.Activation('relu')(x)
    for _ in range(3): # Fewer residual blocks
        residual = x
        x = layers.Conv2D(64, 3, padding='same')(x)
        x = layers.BatchNormalization()(x)
        x = layers.Activation('relu')(x)
        x = layers.Conv2D(64, 3, padding='same')(x)
        x = layers.BatchNormalization()(x)
        x = layers.add([x, residual])
        x = layers.Activation('relu')(x)
        
    value_head = layers.Conv2D(1, 1, padding='same')(x)
    value_head = layers.BatchNormalization()(value_head)
    value_head = layers.Activation('relu')(value_head)
    value_head = layers.Flatten()(value_head)
    value_head = layers.Dense(64, activation='relu')(value_head)
    value_head = layers.Dense(num_players, activation='tanh', name='value')(value_head)

    if not aux_heads:
        return models.Model(inputs=inputs, outputs=value_head)

    # Separate small head off the shared trunk (created after the value path, so
    # the value path's variables keep their order).
    aux = layers.Conv2D(2, 1, padding='same', name='aux_conv')(x)
    aux = layers.BatchNormalization(name='aux_bn')(aux)
    aux = layers.Activation('relu', name='aux_relu')(aux)
    aux = layers.Flatten(name='aux_flatten')(aux)
    aux = layers.Dense(64, activation='relu', name='aux_dense')(aux)
    win_type = layers.Dense(len(AUX_WIN_TYPES), activation='softmax',
                            name='aux_win_type')(aux)
    moves_left = layers.Dense(1, activation='sigmoid', name='aux_moves_left')(aux)
    if not route_head:
        return models.Model(inputs=inputs, outputs=[value_head, win_type, moves_left])

    # Route head (2026-10-10): each player's distance to the Timbuktu end condition as
    # a fraction of 10 build steps (route_features.py). Its own branch, created last,
    # so the layers above keep their order and a file saved without it still loads
    # (SimpleAgent._load_aux_without_route). More channels than aux_conv: it has to
    # tell apart which cities and coastal hexes each player holds.
    route = layers.Conv2D(4, 1, padding='same', name='aux_route_conv')(x)
    route = layers.BatchNormalization(name='aux_route_bn')(route)
    route = layers.Activation('relu', name='aux_route_relu')(route)
    route = layers.Flatten(name='aux_route_flatten')(route)
    route = layers.Dense(64, activation='relu', name='aux_route_dense')(route)
    route = layers.Dense(num_players, activation='sigmoid', name='aux_route_distance')(route)
    return models.Model(inputs=inputs, outputs=[value_head, win_type, moves_left, route])


def value_only_view(full_value_model):
    """The value output of an aux_heads=True model, sharing its layers and weights."""
    return models.Model(inputs=full_value_model.inputs,
                        outputs=full_value_model.get_layer('value').output)
