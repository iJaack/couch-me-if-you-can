import unittest
from unittest.mock import patch
import episodes as a

class Episodes(unittest.TestCase):
    def test_parts_and_title(self):
        def part(n):
            return r'{"__typename":"Season","episodes":[{"__typename":"Episode","videoId":8100000%d,"number":1,"title":"Chapter\x201"}],"numberLabelV2":"Part\x20%d"}'%(n,n)
        page=part(3)+part(4)
        self.assertEqual(a.netflix(page,'lupin',3,1,'Chapter 1'),'81000004')
        self.assertIsNone(a.netflix(page,'lupin',3,1,'Chapter 2'))
        self.assertIsNone(a.netflix(part(3),'lupin',3,1,'Chapter 1'))
    def test_prime(self):
        page='"detail":{"amzn1.dv.gti.8c43a805-f19b-4642-b474-7494b7759e80":{"seasonNumber":3},"id":{"titleType":"episode","episodeNumber":1}}'
        self.assertEqual(a.prime(page,1),'id')
        self.assertIsNone(a.prime(page,2))
        self.assertIsNone(a.prime(page.replace(':3',':2'),1))
    def test_failure(self):
        for result in [OSError(),ValueError()]:
            row=dict(slug='lupin',season=3,episode=1,episodeTitle='Chapter 1',target=['old'])
            with patch.object(a,'fetch',side_effect=result):a.resolve([row])
            self.assertNotIn('target',row)
            self.assertEqual(row['episodeTitle'],'Chapter 1')
