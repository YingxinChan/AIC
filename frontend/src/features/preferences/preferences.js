export const interests = {
  art_museums: 'Art & Museums',
  history_culture: 'History & Culture',
  food_drink: 'Food & Drink',
  nature_parks: 'Nature & Parks',
  shopping: 'Shopping',
  architecture: 'Architecture',
  adventure_sports: 'Adventure & Sports',
  entertainment: 'Entertainment',
  nightlife: 'Nightlife',
  relaxation: 'Relaxation',
}

export const environments = { indoor: 'Indoors', balanced: 'A mix of both', outdoor: 'Outdoors' }
export const defaults = { interests: [], environment_preference: 'balanced' }

export function categoryLabel(activity) {
  const categories = activity.is_swapped ? activity.alternate_categories : activity.original_categories
  return (categories ?? []).map(id => interests[id]).filter(Boolean).join(' · ')
}
