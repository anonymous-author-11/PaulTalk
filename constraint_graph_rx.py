import rustworkx as rx
from collections import defaultdict
from itertools import combinations, product

# Import the rustworkx wrapper and text generator from your utility file
from graph_utils import DiGraph, generate_network_text
from utils import normalize_constraint_name

class UnionFind:
    """A standard, integer-based Union-Find data structure."""
    def __init__(self, n):
        self.parent = list(range(n))
        self.num_sets = n

    def find(self, i):
        """Find the representative for element i with path compression."""
        if self.parent[i] == i:
            return i
        self.parent[i] = self.find(self.parent[i])
        return self.parent[i]

    def union(self, i, j):
        """Merge the sets containing elements i and j. Returns True if a merge occurred."""
        root_i = self.find(i)
        root_j = self.find(j)
        if root_i != root_j:
            self.parent[root_i] = root_j
            self.num_sets -= 1
            return True
        return False

    def __getitem__(self, i):
        """Syntactic sugar for find."""
        return self.find(i)

def create_constraint_graph(constraints):
    """
    Convert constraint tuples into a directed graph with merged equivalent nodes.
    
    This function processes a list of constraints, separates them into equalities (==)
    and inequalities (<, <=, >, >=), and builds a graph.
    
    1.  All variables involved are identified.
    2.  A Union-Find data structure merges all variables connected by '==' into
        equivalence classes.
    3.  A directed graph is created where each node represents an equivalence class.
    4.  Directed edges are added for all inequalities, connecting the representative
        nodes of the variables involved.

    Args:
        constraints: List of tuples (a, op, b) where op is "==", "<", "<=", ">", or ">="
        
    Returns:
        tuple: (G, var_mapping) where G is a DiGraph and var_mapping is a
               dictionary from each variable to its representative node name.
    """
    nodes = set()
    equalities = []
    inequalities = []
    
    for a, op, b in constraints:
        a = normalize_constraint_name(a)
        b = normalize_constraint_name(b)
        nodes.add(a)
        nodes.add(b)
        
        if op == "==":
            equalities.append((a, b))
        elif op in ("<", "<=", ">", ">="):
            # Normalize ">" and ">=" to "<" and "<=" by swapping operands
            if op in (">", ">="):
                a, b = b, a
                op = "<=" if op == ">=" else "<"
            inequalities.append((a, b, op))
        else:
            raise ValueError(f"Unsupported operator: {op}")

    # UnionFind operates on integers, so we create mappings from node names.
    node_list = sorted(list(nodes))
    node_to_int = {node: i for i, node in enumerate(node_list)}
    
    # Process equalities to find equivalence classes.
    uf = UnionFind(len(node_list))
    for a, b in equalities:
        uf.union(node_to_int[a], node_to_int[b])
    
    # Map each variable to the name of its representative node.
    var_mapping = {node: node_list[uf[node_to_int[node]]] for node in node_list}
    
    # Build the graph using the DiGraph wrapper.
    G = DiGraph()
    # Ensure all representative nodes exist in the graph, even if isolated.
    for rep_node in set(var_mapping.values()):
        G._get_or_add_node(rep_node)

    # Add directed edges for all inequalities between representative nodes.
    for a, b, op in inequalities:
        root_a = var_mapping[a]
        root_b = var_mapping[b]
        
        if root_a != root_b:
            G.add_edge(root_a, root_b)
            
    return G, var_mapping

def transform_parameter_graph(G: DiGraph, var_mapping, parameter_names):
    """
    Transforms the graph by iteratively merging non-parameter nodes with all predecessors
    if at least one predecessor is a parameter node. This optimized version avoids
    rebuilding a temporary graph in each iteration.
    
    Args:
        G: DiGraph with nodes as equivalence class representatives.
        var_mapping: Dict mapping original variables to their representatives.
        parameter_names: List of parameter variable names.
        
    Returns:
        tuple: (new_G, new_mapping) - Transformed graph and updated variable mapping.
    """
    graph_nodes = list(G._graph.nodes())
    if not graph_nodes:
        return G, var_mapping

    # Set up UnionFind on the integer indices of the graph nodes.
    node_to_int = {node: i for i, node in enumerate(graph_nodes)}
    int_to_node = {i: node for i, node in enumerate(graph_nodes)}
    uf = UnionFind(len(graph_nodes))

    # Identify which node indices correspond to parameter nodes.
    initial_param_nodes = {var_mapping[param] for param in parameter_names if param in var_mapping}
    param_node_indices = {node_to_int[n] for n in initial_param_nodes if n in node_to_int}

    while True:
        merges_made = 0
        # Check every node in the original graph for potential merges.
        for node_idx, node_data in enumerate(graph_nodes):
            # If the node's current representative is a parameter, it cannot be merged into its predecessors.
            if uf[node_idx] in param_node_indices:
                continue

            predecessor_indices = G._graph.predecessor_indices(node_idx)
            
            # Check if any predecessor's representative is a parameter.
            has_param_predecessor = any(uf[p_idx] in param_node_indices for p_idx in predecessor_indices)

            if has_param_predecessor:
                # Merge this non-parameter node with all its predecessors.
                for p_idx in predecessor_indices:
                    if uf.union(node_idx, p_idx):
                        merges_made += 1
        
        if merges_made == 0:
            break

    # Build final mapping, preferring parameter nodes as representatives.
    groups = defaultdict(list)
    for i, node in enumerate(graph_nodes):
        rep_idx = uf[i]
        groups[rep_idx].append(node)

    final_node_mapping = {}
    for rep_idx, members in groups.items():
        # Choose a parameter as the representative if one exists in the group.
        chosen_rep = next((n for n in members if n in initial_param_nodes), int_to_node[rep_idx])
        for node in members:
            final_node_mapping[node] = chosen_rep

    # Construct the new graph and variable mapping based on the final merges.
    new_var_mapping = {var: final_node_mapping[var_mapping[var]] for var in var_mapping}
    
    new_G = DiGraph()
    for u_idx, v_idx in G._graph.edge_list():
        u_node, v_node = G._graph[u_idx], G._graph[v_idx]
        new_u = final_node_mapping[u_node]
        new_v = final_node_mapping[v_node]
        if new_u != new_v:
            new_G.add_edge(new_u, new_v)

    return new_G, new_var_mapping

def ordered_region_pair(pair):
    return tuple(sorted(pair, key=region_name_key))

def region_name_key(name):
    return name.count("."), len(name), name

def region_pair_key(pair):
    ordered = ordered_region_pair(pair)
    depths = [name.count(".") for name in ordered]
    return max(depths), sum(depths), sum(len(name) for name in ordered), ordered

def is_generated_region_name(name):
    parts = name.replace("_", ".").split(".")
    return any(len(part) == 10 and part.isalpha() and part.islower() for part in parts)

def graph_has_path(graph, var_mapping, source, target):
    source_rep = var_mapping[source]
    target_rep = var_mapping[target]
    if source_rep == target_rep: return True
    source_index = graph._node_to_idx.get(source_rep)
    target_index = graph._node_to_idx.get(target_rep)
    return source_index is not None and target_index is not None and rx.has_path(graph._graph, source_index, target_index)

def nested_region_alias(var_mapping, source, target):
    source_rep = var_mapping[source]
    target_rep = var_mapping[target]
    source_aliases = [name for name, rep in var_mapping.items() if rep == source_rep]
    target_aliases = [name for name, rep in var_mapping.items() if rep == target_rep]
    candidates = set()
    for source_alias, target_alias in product(source_aliases, target_aliases):
        if target_alias.startswith(f"{source_alias}."): candidates.add(source + target_alias[len(source_alias):])
    if not candidates: return None
    return min(candidates, key=lambda name: (name.count("."), len(name), name))

def check_graph_compatibility(G1: DiGraph, var_mapping1, G2: DiGraph, var_mapping2, parameter_names, g1_name, g2_name):
    """
    Check if two constraint graphs satisfy specific compatibility conditions:
    1. Parameters in the same node in G1 must also be in the same node in G2.
    2. Any path from one parameter to another in G1 must also exist in G2.
    
    Args:
        G1: First graph (DiGraph)
        var_mapping1: Variable to representative mapping for G1
        G2: Second graph (DiGraph)
        var_mapping2: Variable to representative mapping for G2
        parameter_names: List of parameter variable names to check
        
    Returns:
        tuple: (bool, str) where str contains reason for failure if bool is False
    """
    for var in parameter_names:
        if var in var_mapping1 and var not in var_mapping2:
            return False, f"Parameter {var} exists in {g1_name} but not in {g2_name}."
    valid_params = [var for var in parameter_names if var in var_mapping1 and var in var_mapping2]
    
    if not valid_params:
        return True, "No valid parameters to check"
    
    alias_mismatches = []
    for p1, p2 in combinations(valid_params, 2):
        if var_mapping1[p1] == var_mapping1[p2] and var_mapping2[p1] != var_mapping2[p2]: alias_mismatches.append((p1, p2))
    if alias_mismatches:
        p1, p2 = ordered_region_pair(min(alias_mismatches, key=region_pair_key))
        message = f"{g1_name} makes regions {p1} and {p2} identical, while {g2_name} keeps them distinct."
        aliases = [name for name in valid_params if var_mapping1[name] == var_mapping1[p1] and name not in (p1, p2)]
        aliases = sorted(aliases, key=region_name_key)
        detail = ""
        if aliases:
            displayed = ", ".join(aliases[:8])
            if len(aliases) > 8: displayed += f", and {len(aliases) - 8} more"
            detail = f"\nOther caller-visible names in that discovered region: {displayed}."
        return False, f"{message}\nMissing relationship in {g2_name}: {p1} == {p2}.{detail}"

    hold_mismatches = []
    for p1, p2 in product(valid_params, repeat=2):
        if p1 == p2: continue
        if graph_has_path(G1, var_mapping1, p1, p2) and not graph_has_path(G2, var_mapping2, p1, p2): hold_mismatches.append((p1, p2))
    if hold_mismatches:
        p1, p2 = min(hold_mismatches, key=region_pair_key)
        message = f"{g1_name} says region {p1} holds {p2}, while {g2_name} does not."
        nested_alias = nested_region_alias(var_mapping1, p1, p2)
        detail = ""
        if nested_alias: detail = f"\nMore precise relationship in {g1_name}: {nested_alias} == {p2}."
        return False, f"{message}\nMissing relationship in {g2_name}: {p1} holds {p2}.{detail}"
    
    return True, "Both conditions are satisfied"

def rename_nodes_with_parameters(G: DiGraph, var_mapping, parameter_names):
    """
    Rename nodes in the graph to use parameter names when possible.
    Otherwise, prefer a source-level name over a generated expression ID.
    
    Args:
        G: DiGraph
        var_mapping: Dictionary mapping original variables to representatives
        parameter_names: List of parameter names
    
    Returns:
        A new DiGraph with renamed nodes and the mapping from old to new names.
    """
    rep_to_vars = defaultdict(list)
    for var, rep in var_mapping.items():
        rep_to_vars[rep].append(var)

    def display_key(name):
        return is_generated_region_name(name), name.startswith("_"), name.count("."), len(name), name
    
    node_mapping = {}
    for node in G._graph.nodes():
        names = rep_to_vars.get(node, [])
        params = sorted(name for name in names if name in parameter_names)
        node_mapping[node] = params[0] if params else min(names, key=display_key, default=node)
    
    # Create a new graph with the relabeled nodes
    renamed_G = DiGraph()
    for u_idx, v_idx in G._graph.edge_list():
        u_old, v_old = G._graph[u_idx], G._graph[v_idx]
        u_new, v_new = node_mapping[u_old], node_mapping[v_old]
        renamed_G.add_edge(u_new, v_new)
        
    # Ensure all nodes are present, even isolated ones
    for old_node, new_node in node_mapping.items():
        renamed_G._get_or_add_node(new_node)

    return renamed_G, node_mapping

def pretty_print_graph(G: DiGraph, var_mapping, parameter_names):
    """
    Generate a user-friendly, text-based representation of the graph.
    It renames nodes to feature parameter names and adds a legend for nodes
    that represent multiple variables.
    
    Args:
        G: DiGraph
        var_mapping: Dictionary mapping original variables to representatives
        parameter_names: List of parameter names
    """
    renamed_G, node_mapping = rename_nodes_with_parameters(G, var_mapping, parameter_names)
    
    # Build the node label dictionary for the key/legend
    node_labels = {}
    rep_to_vars = defaultdict(list)
    for var, rep in var_mapping.items():
        rep_to_vars[rep].append(var)
    
    for node in G._graph.nodes():
        new_name = node_mapping[node]
        all_vars = sorted(rep_to_vars.get(node, []))
        source_vars = [name for name in all_vars if not is_generated_region_name(name)]
        if source_vars: all_vars = source_vars
        # Create a label only if the node represents more than one var, or its name is not the var itself.
        if len(all_vars) > 1 or (all_vars and all_vars[0] != new_name):
            label = f"{new_name} [{', '.join(all_vars)}]"
            node_labels[new_name] = label
    
    # Generate the graph visualization using the utility function
    text_lines = list(generate_network_text(renamed_G._graph))
    text_repr = "\n".join(text_lines)
    
    # Add the node labels key
    if node_labels:
        text_repr += "\n\nNode labels:\n"
        for node, label in sorted(node_labels.items()):
            text_repr += f"  {label}\n"
            
    return text_repr

def transform_until_stable(G: DiGraph, var_mapping: dict, parameter_names: list) -> tuple:
    """
    Perform comprehensive graph transformations to enforce two core consistency rules,
    iterating until the graph state stabilizes.
    
    Rules Enforced:
    1. Parameter Postfix Propagation
       - If a node contains parameter A and variable B, and points to a node containing B.foo,
         then A.foo will be added to the target node if not already present.
       - This ensures parameter attributes propagate through reference chains.

    2. Postfix-Based Successor Merging with Prefix Check
       - If a node points to two nodes containing X.postfix and Y.postfix (same postfix),
         they will be merged ONLY IF both X and Y exist in the pointing node.
       - This prevents spurious merges by verifying prefix coexistence in the parent node.

    Args:
        G: DiGraph representing constraint relationships.
        var_mapping: Dictionary mapping original variables to their current representatives.
        parameter_names: List of variables considered parameters.

    Returns:
        tuple: (transformed_graph, updated_mapping) where:
            transformed_graph: DiGraph with nodes merged according to the rules.
            updated_mapping: Dictionary with new representative assignments for all variables.

    Implementation Notes:
        - Uses a Union-Find data structure for efficient merge tracking of nodes.
        - Processes rules iteratively in a loop until a full pass over the graph
          results in no new merges or variable additions.
        - Pre-computes a map of representatives to their contained variables each
          iteration for efficient lookups.
    """
    param_set = set(parameter_names)
    
    graph_nodes = list(G._graph.nodes())
    if not graph_nodes:
        return G, var_mapping
        
    # Initialize mappings between node names and integer indices for UnionFind.
    node_to_int = {node: i for i, node in enumerate(graph_nodes)}
    int_to_node = {i: node for i, node in enumerate(graph_nodes)}
    uf = UnionFind(len(graph_nodes))

    # Create a mutable copy of the mapping to allow for new variable additions.
    current_var_mapping = var_mapping.copy()

    # --- Main Stabilization Loop ---
    # This loop continues as long as the rules make changes to the graph structure (merges)
    # or variable assignments.
    while True:
        changes_made = 0
        
        # Pre-compute a map from each representative's index to the set of variables it contains.
        # This is done once per iteration for efficiency, avoiding repeated lookups.
        rep_to_vars_map = defaultdict(set)
        for var, rep in current_var_mapping.items():
            if rep not in node_to_int: continue
            rep_idx = uf[node_to_int[rep]]
            rep_to_vars_map[rep_idx].add(var)

        rep_to_successors_map = defaultdict(set)
        for source_idx, target_idx in G._graph.edge_list():
            source_rep_idx = uf[source_idx]
            target_rep_idx = uf[target_idx]
            if source_rep_idx == target_rep_idx: continue
            rep_to_successors_map[source_rep_idx].add(target_rep_idx)

        # --- Rule 1: Parameter Postfix Propagation ---
        # If Node(A, B) -> Node(B.foo), then Node(B.foo) becomes Node(B.foo, A.foo).
        propagations = []
        for rep_idx, variables in rep_to_vars_map.items():
            params = variables & param_set
            non_params = variables - param_set
            if not params or not non_params: continue
            successor_indices = rep_to_successors_map.get(rep_idx, ())
            successors = ((uf[index], var) for index in successor_indices for var in rep_to_vars_map.get(uf[index], ()) if "." in var)
            paths = ((rep, var.rsplit(".", 1)) for rep, var in successors)
            propagations.extend((rep, f"{param}.{suffix}") for rep, (prefix, suffix) in paths if prefix in non_params for param in params)

        unmapped = ((rep, var) for rep, var in propagations if var in param_set and var not in current_var_mapping)
        new_vars = {var:rep for rep, var in unmapped}
        current_var_mapping.update({new_var:int_to_node[rep_idx] for new_var, rep_idx in new_vars.items()})
        for new_var, rep_idx in new_vars.items(): rep_to_vars_map[rep_idx].add(new_var)
        changes_made += len(new_vars)

        for succ_rep_idx, new_var in propagations:
            if new_var not in param_set: continue
            existing_rep_node = current_var_mapping[new_var]
            if existing_rep_node not in node_to_int: continue
            existing_rep_idx = uf[node_to_int[existing_rep_node]]
            changes_made += uf.union(existing_rep_idx, succ_rep_idx)
        
        # --- Rule 2: Postfix-Based Successor Merging with Prefix Check ---
        # If Node(X, Y) -> Node(X.foo) and Node(X, Y) -> Node(Y.foo), merge the two successor nodes.
        successor_reps = {rep:{uf[index] for index in indices} for rep, indices in rep_to_successors_map.items()}
        parent_successors = ((variables, successor_reps.get(rep, ())) for rep, variables in rep_to_vars_map.items())
        paired_successors = ((variables, combinations(sorted(reps), 2)) for variables, reps in parent_successors)
        successor_pairs = ((variables, first, second) for variables, pairs in paired_successors for first, second in pairs)
        for variables_in_parent, b_rep_idx, c_rep_idx in successor_pairs:
            if uf[b_rep_idx] == uf[c_rep_idx]: continue
            b_paths = [var.rsplit('.', 1) for var in rep_to_vars_map.get(b_rep_idx, ()) if '.' in var]
            c_paths = [var.rsplit('.', 1) for var in rep_to_vars_map.get(c_rep_idx, ()) if '.' in var]
            b_postfixes = {postfix for prefix, postfix in b_paths if prefix in variables_in_parent}
            c_postfixes = {postfix for prefix, postfix in c_paths if prefix in variables_in_parent}
            should_merge = not b_postfixes.isdisjoint(c_postfixes)
            if not should_merge: continue
            changes_made += uf.union(b_rep_idx, c_rep_idx)
        
        if changes_made == 0:
            break

    # --- Final Graph Construction ---
    # Create the final graph and mappings based on the converged UnionFind state.
    final_mapping = {var: int_to_node[uf[node_to_int[rep]]] for var, rep in current_var_mapping.items() if rep in node_to_int}
    
    final_G = DiGraph()
    for u_idx, v_idx in G._graph.edge_list():
        new_u = int_to_node[uf[u_idx]]
        new_v = int_to_node[uf[v_idx]]
        if new_u != new_v:
            final_G.add_edge(new_u, new_v)
            
    # Ensure all nodes, including any new ones created from new variables, are in the graph.
    for rep_node in set(final_mapping.values()):
        final_G._get_or_add_node(rep_node)

    return final_G, final_mapping
