"""Constrain one ICE link on the single-PC fixture and check actual selected paths."""

import json


PROBE = r"""(partners => {
    const native = window.RTCPeerConnection;
    const peers = window.mixedRouteProbe = {};
    const isDirect = candidate => /\btyp (host|srflx|prflx)\b/.test(candidate);
    let next = 0;
    window.RTCPeerConnection = class extends native {
        constructor(config) {
            super(config);
            const partner = partners[next++];
            peers[partner.name] = { connection: this, removed: 0 };
            if (!partner.limit) return;
            const probe = peers[partner.name];
            const add = this.addIceCandidate.bind(this);
            this.addIceCandidate = candidate => {
                if (!isDirect(candidate?.candidate)) return add(candidate);
                probe.removed++;
                return Promise.resolve();
            };
            const set = this.setRemoteDescription.bind(this);
            this.setRemoteDescription = description => {
                const sdp = description.sdp.split('\r\n').filter(line => {
                    if (!line.startsWith('a=candidate:') || !isDirect(line)) return true;
                    probe.removed++;
                    return false;
                }).join('\r\n');
                return set({ type: description.type, sdp });
            };
        }
    };
})"""


STATS = """async () => {
    const result = {};
    for (const [partner, probe] of Object.entries(window.mixedRouteProbe)) {
        const stats = await probe.connection.getStats();
        const transport = [...stats.values()].find(record => record.selectedCandidatePairId);
        const pair = stats.get(transport?.selectedCandidatePairId);
        const local = stats.get(pair?.localCandidateId);
        const remote = stats.get(pair?.remoteCandidateId);
        const channel = [...stats.values()].find(record => record.type === 'data-channel' &&
            record.label === 'swarm-blocks');
        result[partner] = { removed: probe.removed, local: local?.candidateType, remote: remote?.candidateType,
            protocol: local?.protocol, relayProtocol: local?.relayProtocol,
            state: channel?.state, bytesReceived: channel?.bytesReceived, bytesSent: channel?.bytesSent };
    }
    return result;
}"""


def install_route_probe(pages):
    for slot, page in pages.items():
        partners = [{'name': peer, 'limit': {slot, peer} == {'B', 'C'}} for peer in 'ABC' if peer != slot]
        page.add_init_script(f'{PROBE}({json.dumps(partners)})')


def verify_mixed(observations):
    receipt_links = set()
    for slot, observed in observations.items():
        routes, stats = observed['routes'], observed['rtcStats']
        assert set(routes) == set(stats) == set('ABC') - {slot}
        for partner, route in routes.items():
            path = stats[partner]
            relay = {slot, partner} == {'B', 'C'}
            assert (path['removed'] > 0) == relay
            assert path['state'] == 'open'
            assert path['local'] == route['localCandidateType']
            assert path['remote'] == route['remoteCandidateType']
            assert path['protocol'] == route['protocol']
            assert ('relay' in (path['local'], path['remote'])) == relay
            assert route['label'] == ('TURN' if relay else 'Напрямую')
        for receipt in observed['receipts']:
            sender = receipt['sender']
            link = ''.join(sorted((slot, sender)))
            relay = link == 'BC'
            assert ('relay' in (receipt['route']['localCandidateType'],
                                receipt['route']['remoteCandidateType'])) == relay
            receipt_links.add(link)
    assert receipt_links == {'AB', 'AC', 'BC'}, 'No verified block receipt on at least one pair'
