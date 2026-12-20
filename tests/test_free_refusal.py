"""Free refusal needs an observed semantic miss and weak declared evidence."""
import unittest

from capalith import answer
from capalith.settings import defaults, SettingsError, _validate_answer
from tests.test_answer import candidate, result


class FreeRefusalTests(unittest.TestCase):
    def setUp(self):
        self.config = {**defaults()['answer'], 'refuse_unsupported': True}

    def record(self, description='Save timestamps from editor buffers.', query='simulate comet orbit from meteor timestamps'):
        value = result([candidate('editor-log', description=description, description_hits=1)], query=query)
        value['semantic'] = {'status':'no_match','best_similarity':.63}
        return value

    def test_below_gate_meaning_and_one_incidental_word_do_not_claim_a_match(self):
        status, signal = answer.judge(self.record(), self.config)
        self.assertEqual('no_match', status)
        self.assertIn('semantic', signal)

    def test_default_keeps_the_nearest_result_available_without_refusal_opt_in(self):
        self.assertEqual('possible', answer.judge(self.record(), defaults()['answer'])[0])

    def test_strong_declared_lexical_evidence_keeps_a_below_gate_match_available(self):
        value = self.record(description='Simulate comet orbit from meteor timestamps.')
        self.assertEqual('possible', answer.judge(value, self.config)[0])

    def test_a_short_keyword_lookup_is_too_little_query_evidence_to_refuse(self):
        self.assertEqual('possible', answer.judge(self.record(query='timestamps'), self.config)[0])

    def test_the_configured_evidence_boundary_is_distinct_useful_terms(self):
        below = self.record(description='Inspect comet orbit.')
        at = self.record(description='Inspect comet orbit timestamps.')
        self.assertEqual('no_match', answer.judge(below, self.config)[0])
        self.assertEqual('possible', answer.judge(at, self.config)[0])

    def test_an_unavailable_or_stale_model_cannot_establish_this_refusal(self):
        for state in ('unavailable','stale'):
            value = self.record()
            value['semantic']['status'] = state
            self.assertEqual('possible', answer.judge(value, self.config)[0])
        value = self.record()
        del value['semantic']['best_similarity']
        self.assertEqual('possible', answer.judge(value, self.config)[0])

    def test_explicit_owner_floor_still_refuses_even_with_strong_lexical_evidence(self):
        value = self.record(description='Simulate comet orbit from meteor timestamps.')
        self.assertEqual('no_match', answer.judge(value, {**self.config,'refuse_below':.7})[0])

    def test_exact_names_and_accepted_ai_still_have_their_existing_precedence(self):
        value = self.record(query='editor-log')
        self.assertEqual('exact', answer.judge(value, self.config)[0])
        value = self.record()
        value['ranking'] = {'path':'ai','none_probability':.01}
        value['candidates'][0]['score']['ai_relevance'] = .99
        self.assertEqual('good', answer.judge(value, self.config)[0])

    def test_the_owner_can_disable_an_opted_in_unsupported_refusal(self):
        self.assertEqual('possible', answer.judge(self.record(), {**self.config,'refuse_unsupported':False})[0])

    def test_refusal_evidence_threshold_must_be_positive(self):
        with self.assertRaises(SettingsError):
            _validate_answer({**self.config,'refusal_min_terms':0})


if __name__ == '__main__':
    unittest.main()
