from collections import Counter, defaultdict
from .contracts import Candidate, bm25, content, rank_fuse, reachable, text_counts
from ..watch_preferences.service import eligible_terms


def universe(view, request, groups):
    for entry in view.records:
        if entry['kind'] != 'bulletin' or not reachable(entry, request) or entry['id'] in view.masked:
            continue
        allowed = entry.get('groups', ())
        if allowed and not set(allowed).intersection(groups):
            continue
        yield entry


def query_terms(request):
    included, excluded = eligible_terms(request)
    include = set(text_counts(' '.join(included)))
    exclude = set(text_counts(' '.join(excluded)))
    return include - exclude, exclude


def postings(entries, banned):
    by_id = {}
    keyword_index = defaultdict(dict)
    lengths = {}
    for entry in entries:
        counts = text_counts(content(entry))
        if banned & counts.keys():
            continue
        identity = entry['id']
        by_id[identity] = entry
        lengths[identity] = sum(counts.values())
        for word, count in counts.items():
            keyword_index[word][identity] = count
    return by_id, keyword_index, lengths


def lexical(entries, query, banned):
    index, inverted, lengths = postings(entries, banned)
    if not query or not lengths:
        return []
    mean_length = sum(lengths.values()) / len(lengths)
    frequencies = {term: len(inverted.get(term, {})) for term in query}
    matches = defaultdict(set)
    for term in query:
        for identity in inverted.get(term, {}):
            matches[identity].add(term)
    result = []
    for identity, on in matches.items():
        bag = text_counts(content(index[identity]))
        score = bm25(sorted(on), bag, frequencies, len(lengths), mean_length)
        result.append(Candidate(index[identity], score, ('postings',), frozenset(on)))
    return sorted(result, key=lambda hit: (-hit.strength, hit.identity))


def fuse(lists):
    # Preserve rank rather than combining incompatible scores.
    details = {hit.identity: hit.row for hits in lists.values() for hit in hits}
    evidence = defaultdict(set)
    for hits in lists.values():
        for hit in hits:
            evidence[hit.identity].update(hit.terms)
    fused = rank_fuse({source: (hit.identity for hit in hits) for source, hits in lists.items()})
    return sorted((Candidate(details[identity], score, channels, frozenset(evidence[identity]))
                   for identity, (score, channels) in fused.items()), key=lambda x: (-x.strength, x.identity))


from ..watch_preferences.contracts import InputProblem, instant


def retrieve(view, request, groups):
    keywords, excluded = query_terms(request)
    watched = set(request.facts.get('zones', ()))
    rows = tuple(universe(view, request, groups))
    timely = []
    for note in rows:
        attributes = note.get('attributes', {})
        try:
            seen = instant(attributes.get('issued_at'), 'issued_at')
        except InputProblem:
            continue
        zone = attributes.get('zone')
        seconds = (request.at - seen).total_seconds()
        if not isinstance(zone, str) or zone not in watched or not 0 <= seconds <= 3600:
            continue
        if excluded.intersection(text_counts(content(note))):
            continue
        timely.append(Candidate(note, 1 / (1 + seconds / 60), ('watchlist',), frozenset((zone,))))
    return fuse({'watch-zones': sorted(timely, key=lambda hit: (-hit.strength, hit.identity)),
                 'headline': lexical(rows, keywords, excluded)}), {'subscribed_zones': sorted(watched)}


def carry(candidates, rows, identities, excluded=()):
    """Keep still-live bulletins from an earlier slate in the candidate pool.

    A continuation must be able to hand back an unread bulletin the shift was
    already shown, even when the follow-up wording no longer matches it.  The
    follow-up's own exclusions still win, so a term the editor removed on
    purpose does not come back through the carry channel.
    """
    present = {hit.identity for hit in candidates}
    by_id = {row['id']: row for row in rows}
    extra = []
    for identity in identities:
        row = by_id.get(identity)
        if row is None or identity in present:
            continue
        if excluded and excluded.intersection(text_counts(content(row))):
            continue
        present.add(identity)
        extra.append(Candidate(row, 0.5, ('carry',), frozenset()))
    return [*candidates, *extra]


def recall_channel_receipt(candidates, view):
    sources = Counter()
    admission_pairs = set()
    for hit in candidates:
        for channel in hit.channels:
            channel_key = (hit.identity, channel)
            if channel_key in admission_pairs:
                continue
            admission_pairs.add(channel_key)
            sources[channel] += 1
    facets = {}
    for hit in candidates:
        attributes = hit.row.get('attributes', {})
        incident_link = attributes.get('incident')
        if isinstance(incident_link, str):
            facets.setdefault('incident', set()).add(incident_link)
        catchment_station = attributes.get('station')
        if isinstance(catchment_station, str):
            facets.setdefault('station', set()).add(catchment_station)
    return {'view_generation':view.generation, 'source_counts':dict(sorted(sources.items())),
            'facet_cardinality':{key:len(values) for key,values in sorted(facets.items())}}
